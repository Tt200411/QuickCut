"""QC-MF-001 运行准备与离线预检；不实现检索排名或正式评测。"""
from __future__ import annotations

import argparse
import ast
import csv
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request

PROJECT = Path(__file__).resolve().parents[1]
WORK = PROJECT.parent
RUNTIME = WORK / "outputs/experiments/QC-MF-001/runtime"
COMMIT = "28f271863da11e2b204712a2259622591c5c1ccc"
BASE_PYTHON = Path.home() / ".workbuddy/binaries/python/versions/3.13.12/bin/python3"
VENV = Path.home() / ".workbuddy/binaries/python/envs/qc-mf-001-runtime"
SOURCES = PROJECT / "examples/retrieval_experiment/QC-MF-001/sources.json"
PROTOCOL = SOURCES.with_name("protocol.json")
LIMIT = 4_900_000_000  # 严格小于用户的 5 GB 上限，含失败与探测预留。
ROOT_REQUIREMENTS = ["torch==2.8.0", "torchvision==0.23.0", "open-clip-torch==2.32.0",
                     "transformers==4.57.6", "sentencepiece==0.2.1", "imageio-ffmpeg==0.6.0"]


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def valid(path, size, sha):
    path = Path(path)
    return path.is_file() and path.stat().st_size == size and digest(path) == sha


def load(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def dump(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    temp.replace(path)


def model_specs():
    tree = ast.parse((PROJECT / "scripts/setup_vision.py").read_text())
    return next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "MODELS" for t in n.targets))


def parse_pointer(text):
    match = re.fullmatch(r"\s*version https://git-lfs.github.com/spec/v1\noid sha256:([0-9a-f]{64})\nsize ([0-9]+)\s*", text)
    if not match:
        raise ValueError("固定提交对象不是有效 LFS 指针")
    return match[1], int(match[2])


def pts_summary(frames):
    times = [float(f["best_effort_timestamp_time"]) for f in frames
             if f.get("best_effort_timestamp_time") not in (None, "N/A")]
    deltas = [b - a for a, b in zip(times, times[1:])]
    return {"decoded_frames": len(frames), "timestamped_frames": len(times),
            "missing_timestamps": len(frames) - len(times),
            "non_increasing": sum(d <= 0 for d in deltas),
            "first_seconds": times[0] if times else None,
            "last_seconds": times[-1] if times else None,
            "min_delta_seconds": min(deltas) if deltas else None,
            "max_delta_seconds": max(deltas) if deltas else None,
            "delta_variation_seconds": max(deltas) - min(deltas) if deltas else None}


class Runtime:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.python = VENV / "bin/python"
        self.logs = self.root / "logs"
        self.logs.mkdir(exist_ok=True)

    def record(self, event):
        with (self.root / "commands.jsonl").open("a") as stream:
            stream.write(json.dumps({"at": now(), **event}, ensure_ascii=False) + "\n")

    def run(self, name, args, *, env=None, timeout=1200, check=True):
        stamp = str(time.time_ns())
        start = time.monotonic()
        args = list(map(str, args))
        output = self.logs / f"{name}-{stamp}.stdout"
        error = self.logs / f"{name}-{stamp}.stderr"
        with output.open("w") as out, error.open("w") as err:
            try:
                result = subprocess.run(args, cwd=PROJECT, stdout=out, stderr=err,
                                        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", **(env or {})},
                                        text=True, timeout=timeout)
                code = result.returncode
            except (OSError, subprocess.TimeoutExpired) as exc:
                err.write(str(exc))
                code = -1
        event = {"kind": "command", "name": name, "argv": args, "cwd": str(PROJECT),
                 "environment_overrides": env or {}, "returncode": code,
                 "elapsed_seconds": round(time.monotonic() - start, 3),
                 "stdout": str(output), "stderr": str(error)}
        self.record(event)
        print(json.dumps({"step": name, "returncode": code, "seconds": event["elapsed_seconds"]}), flush=True)
        if check and code:
            raise RuntimeError(f"{name} 失败，查看 {error}")
        return output.read_text(), error.read_text(), code

    def budget(self, additional):
        ledger = load(self.root / "download-ledger.json", {"charged_bytes": 10_000_000, "entries": []})
        if ledger["charged_bytes"] + additional >= LIMIT:
            raise RuntimeError("总下载预算不足，停止，不自动重试")
        if shutil.disk_usage(self.root).free < additional + 2_000_000_000:
            raise RuntimeError("可用磁盘不足")
        return ledger

    def charge(self, amount, reason):
        with (self.root / ".budget.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            ledger = self.budget(amount)
            ledger["charged_bytes"] += amount
            ledger["entries"].append({"at": now(), "reserved_bytes": amount, "reason": reason})
            dump(self.root / "download-ledger.json", ledger)

    def fetch(self, url, target, size, sha):
        target = Path(target)
        if valid(target, size, sha):
            self.record({"kind": "reuse_verified", "path": str(target), "bytes": size, "sha256": sha})
            return
        self.charge(size, url)
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_suffix(target.suffix + ".partial")
        if partial.exists():
            raise RuntimeError(f"存在失败下载 {partial}；先诊断，不循环覆盖重试")
        start = time.monotonic()
        downloaded = 0
        event = {"kind": "download", "url": url, "path": str(target), "expected_bytes": size}
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "QC-MF-001-preflight/1"})
            with urllib.request.urlopen(req, timeout=90) as response, partial.open("xb") as out:
                event["http_status"] = response.status
                event["content_length"] = response.headers.get("Content-Length")
                while True:
                    chunk = response.read(min(1024 * 1024, size - downloaded + 1))
                    if not chunk:
                        break
                    downloaded += len(chunk)
                    if downloaded > size:
                        raise RuntimeError("响应超过已核验文件大小")
                    out.write(chunk)
            if not valid(partial, size, sha):
                raise RuntimeError("下载大小或 SHA-256 不符")
            partial.replace(target)
            event.update(status="verified", sha256=sha)
        except Exception as exc:
            event.update(status="error", error=str(exc))
            raise
        finally:
            event.update(downloaded_bytes=downloaded, elapsed_seconds=round(time.monotonic() - start, 3))
            self.record(event)
            print(json.dumps({k: v for k, v in event.items() if k not in {"url"}}, ensure_ascii=False), flush=True)

    def initialize(self):
        protocol = load(PROTOCOL)
        snapshots = [self.root / "models" / repo.replace("/", "--") / rev for repo, rev, _ in model_specs()]
        environment = {"QUICKCUT_ENCODER": "openclip", "QUICKCUT_CLIP_MODEL": "nllb-clip-base",
                       "QUICKCUT_CLIP_PRETRAINED": str(snapshots[0] / "open_clip_pytorch_model.bin"),
                       "QUICKCUT_CLIP_TEXT_MODEL": str(snapshots[1]),
                       "QUICKCUT_CLIP_MODEL_REVISION": model_specs()[0][1],
                       "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "TOKENIZERS_PARALLELISM": "false"}
        config = {"experiment_id": "QC-MF-001", "created_at": now(),
                  "status": "preregistered_proposal_pending_human_freeze", "formally_frozen": False,
                  "original_controlled_settings": protocol["controlled_settings"],
                  "proposed_controlled_settings": {**protocol["controlled_settings"],
                    "encoder": "OpenCLIP nllb-clip-base", "pretrained": model_specs()[0][0], "device": "cpu"},
                  "deviations": ["中文查询拟用与 setup_vision.py 生产部署相同的 NLLB-CLIP；偏离原 MobileCLIP-S2/datacompdr 协议，尚未人类冻结",
                                 "使用现有隔离 Python 3.13.12，偏离 setup_vision.py 的 3.11.15 与未验证包 pins；仅以可获取 wheel 和实际锁文件为准"],
                  "environment": environment, "python": str(self.python), "source_commit": COMMIT,
                  "mechanism": {"retrieval.py": "Retriever._encoder_lazy -> make_encoder；真实图片由 encode_image 处理",
                                "vision.py": "本 checkout 不存在 vision.py；实际模型加载在 quickcut/encoder.py:164-207",
                                "encoder.py": "QUICKCUT_CLIP_PRETRAINED 直接读取本地 checkpoint；TEXT_MODEL 使用本地 HF 配置与 tokenizer，禁止下载重复 text tower",
                                "setup_vision.py": "仅从 AST 读取固定 revision/size/SHA256；不执行原安装程序"},
                  "formal_ranking_run": False, "ground_truth_created": False}
        path = self.root / "preregistered-proposal.json"
        if not path.exists():
            dump(path, config)
        evidence = {}
        for p in [SOURCES, PROTOCOL, PROJECT / "quickcut/retrieval.py", PROJECT / "quickcut/encoder.py", PROJECT / "scripts/setup_vision.py"]:
            evidence[str(p)] = {"sha256": digest(p), "bytes": p.stat().st_size}
        dump(self.root / "code-input-hashes.json", evidence)
        self.run("baseline-git-status", ["git", "status", "--short"])
        self.run("disk", ["df", "-h", self.root])
        self.run("python-base", [BASE_PYTHON, "-I", "-c", "import sys,platform; print(sys.version); print(platform.platform()); print(sys.executable)"])

    def environment(self):
        self.initialize()
        releases = {}
        for pin in ROOT_REQUIREMENTS:
            name, version = pin.split("==")
            url = f"https://pypi.org/pypi/{name}/{version}/json"
            with urllib.request.urlopen(url, timeout=45) as response:
                data = json.load(response)
            releases[pin] = {"url": url, "requires_python": data["info"]["requires_python"],
                             "files": [{k: f[k] for k in ("filename", "size", "digests", "url", "yanked")} for f in data["urls"]]}
        dump(self.root / "available-releases.json", releases)
        if not self.python.exists():
            self.run("create-venv", [BASE_PYTHON, "-m", "venv", VENV])
        self.run("venv-identity", [self.python, "-I", "-c", "import sys; print(sys.version); print(sys.prefix); print(sys.base_prefix); assert sys.prefix != sys.base_prefix"])
        report = self.root / "pip-resolution.json"
        if not report.exists():
            # pip dry-run 可能下载 wheel；提前保守预留 400 MB，并保留完整 stdout。
            self.charge(400_000_000, "pip dry-run wheel/metadata conservative reserve")
            self.run("pip-resolve", [self.python, "-m", "pip", "install", "--dry-run", "--ignore-installed",
                                     "--only-binary=:all:", "--disable-pip-version-check", "--retries", "0",
                                     "--index-url", "https://pypi.org/simple", "--report", report, *ROOT_REQUIREMENTS])
        resolved = load(report)["install"]
        wheelhouse = self.root / "wheelhouse"
        wheelhouse.mkdir(exist_ok=True)
        locks, wheels = [], []
        for item in resolved:
            name, version = item["metadata"]["name"], item["metadata"]["version"]
            info = item["download_info"]
            with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=45) as response:
                release = json.load(response)
            filename = urllib.parse.unquote(urllib.parse.urlparse(info["url"]).path.rsplit("/", 1)[1])
            record = next(f for f in release["urls"] if f["filename"] == filename)
            sha = info["archive_info"]["hashes"]["sha256"]
            if record["digests"]["sha256"] != sha or record["yanked"]:
                raise RuntimeError("发行文件哈希不符或已撤回")
            wheel = wheelhouse / filename
            self.fetch(info["url"], wheel, record["size"], sha)
            wheels.append(wheel)
            locks.append(f"{name}=={version} --hash=sha256:{sha}")
        (self.root / "requirements.lock").write_text("\n".join(sorted(locks)) + "\n")
        self.run("pip-install-offline", [self.python, "-m", "pip", "install", "--no-index", "--find-links", wheelhouse,
                                           "--require-hashes", "-r", self.root / "requirements.lock"])
        self.run("pip-check", [self.python, "-m", "pip", "check"])
        stdout, _, _ = self.run("pip-freeze", [self.python, "-m", "pip", "freeze", "--all"])
        (self.root / "installed.freeze.txt").write_text(stdout)
        stdout, _, _ = self.run("import-runtime", [self.python, "-c",
            "import json,sys,torch,torchvision,open_clip,transformers,imageio_ffmpeg; from importlib.metadata import version; "
            "print(json.dumps({'python':sys.version,'isolated':sys.prefix!=sys.base_prefix,'torch':torch.__version__,"
            "'torchvision':torchvision.__version__,'open_clip':version('open-clip-torch'),'transformers':transformers.__version__,"
            "'ffmpeg':imageio_ffmpeg.get_ffmpeg_exe(),'model_config':open_clip.get_model_config('nllb-clip-base')}))"])
        dump(self.root / "environment.json", {"status": "ready", "checked_at": now(), **json.loads(stdout)})

    def assets(self, kind, model_endpoint="https://huggingface.co"):
        specs = []
        if kind == "media":
            for source in load(SOURCES):
                relative = (SOURCES.parent / source["path"]).resolve().relative_to(PROJECT)
                text, _, _ = self.run("lfs-pointer-" + relative.stem, ["git", "show", COMMIT + ":" + relative.as_posix()])
                sha, size = parse_pointer(text)
                specs.append({**source, "repository_path": str(relative), "commit": COMMIT,
                              "local_path": str(self.root / "media" / relative.name), "sha256": sha, "bytes": size,
                              "url": f"https://media.githubusercontent.com/media/Tt200411/QuickCut/{COMMIT}/{urllib.parse.quote(relative.as_posix())}"})
        else:
            for repo, revision, files in model_specs():
                for filename, (size, sha) in files.items():
                    specs.append({"repo": repo, "revision": revision, "bytes": size, "sha256": sha,
                                  "local_path": str(self.root / "models" / repo.replace("/", "--") / revision / filename),
                                  "url": f"{os.environ.get('QC_MF_MODEL_ENDPOINT', model_endpoint).rstrip('/')}/{repo}/resolve/{revision}/{filename}"})
        dump(self.root / f"{kind}-manifest.json", specs)
        self.budget(sum(s["bytes"] for s in specs if not valid(s["local_path"], s["bytes"], s["sha256"])))
        errors = []
        for spec in specs:
            try:
                self.fetch(spec["url"], spec["local_path"], spec["bytes"], spec["sha256"])
            except Exception as exc:
                errors.append({"path": spec["local_path"], "error": str(exc)})
        dump(self.root / f"{kind}-download-status.json", {"at": now(), "errors": errors})
        if errors:
            raise RuntimeError(f"{kind} 有 {len(errors)} 个下载失败；详见状态与日志")

    def inspect_media(self):
        requested = WORK / "outputs/media-tools/ffprobe"
        fallback = Path.home() / ".workbuddy/binaries/media/ffprobe"
        ffprobe = requested if requested.is_file() else fallback
        stdout, _, _ = self.run("imageio-ffmpeg-path", [self.python, "-c", "import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())"])
        ffmpeg = stdout.strip()
        dump(self.root / "media-tools.json", {"requested_ffprobe": str(requested), "requested_exists": requested.exists(),
             "actual_ffprobe": str(ffprobe), "fallback_reason": None if requested.exists() else "指定目录为空；使用已有隔离 media/ffprobe，不下载或修改仓库",
             "ffprobe_sha256": digest(ffprobe), "ffmpeg": ffmpeg, "ffmpeg_sha256": digest(ffmpeg)})
        self.run("ffprobe-version", [ffprobe, "-version"])
        self.run("ffmpeg-version", [ffmpeg, "-version"])
        results = []
        for source in load(self.root / "media-manifest.json", []):
            path = Path(source["local_path"])
            start = time.monotonic()
            entry = {"path": str(path), "source_key": source["source_key"], "origin": source["origin"],
                     "sha256": source["sha256"], "bytes": source["bytes"]}
            try:
                if not valid(path, source["bytes"], source["sha256"]):
                    raise RuntimeError("缺原文件或 LFS hash/size 不符")
                stdout, stderr, _ = self.run("metadata-" + path.stem, [ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", path])
                metadata = json.loads(stdout)
                videos = [s for s in metadata["streams"] if s["codec_type"] == "video"]
                if not videos:
                    raise RuntimeError("无视频流")
                video = videos[0]
                stdout, pts_error, pts_code = self.run("pts-" + path.stem, [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_frames",
                    "-show_entries", "frame=pts_time,best_effort_timestamp_time,pkt_dts_time,duration_time", "-of", "json", path], check=False)
                pts = pts_summary(json.loads(stdout).get("frames", [])) if pts_code == 0 else {}
                _, decode_error, decode_code = self.run("decode-" + path.stem,
                    [ffmpeg, "-nostdin", "-v", "error", "-xerror", "-err_detect", "explode", "-i", path, "-map", "0:v:0", "-an", "-f", "null", "-"], check=False)
                duration = float(metadata.get("format", {}).get("duration") or video.get("duration") or 0)
                rotation = [s.get("rotation") for s in video.get("side_data_list", []) if "rotation" in s]
                if "rotate" in video.get("tags", {}):
                    rotation.append(video["tags"]["rotate"])
                problems = []
                if pts_code or pts_error or not pts.get("decoded_frames") or pts.get("missing_timestamps") or pts.get("non_increasing"):
                    problems.append("PTS 或帧解码需复查")
                if decode_code or decode_error or stderr:
                    problems.append("完整视频解码或容器诊断非空")
                if duration <= 0:
                    problems.append("时长无效")
                entry.update(status="verified" if not problems else "needs_review", metadata=metadata,
                             duration_seconds=duration, r_frame_rate=video.get("r_frame_rate"), avg_frame_rate=video.get("avg_frame_rate"),
                             rotation_degrees=rotation or [0], pts=pts, decode_returncode=decode_code,
                             decode_error=decode_error, pts_error=pts_error,
                             transcode_required=bool(problems), transcode_reasons=problems,
                             transcode_scope="仅针对当前 ffmpeg 抽帧路径；剪辑器交付兼容性另评估。未转码。",
                             original_at_least_5min=duration >= 300)
            except Exception as exc:
                entry.update(status="error", error=str(exc))
            entry["elapsed_seconds"] = round(time.monotonic() - start, 3)
            results.append(entry)
            dump(self.root / "media-validation.json", {"at": now(), "videos": results})

    def smoke(self):
        config = load(self.root / "preregistered-proposal.json")
        for spec in load(self.root / "model-manifest.json", []):
            if not valid(spec["local_path"], spec["bytes"], spec["sha256"]):
                raise RuntimeError("模型哈希未通过；不运行 smoke")
        if not load(self.root / "model-manifest.json"):
            raise RuntimeError("缺模型清单")
        environment = load(self.root / "environment.json")
        source = load(self.root / "media-manifest.json")[0]
        if not valid(source["local_path"], source["bytes"], source["sha256"]):
            raise RuntimeError("smoke 原视频校验失败")
        frame = self.root / "smoke-frame.png"
        self.run("smoke-extract-frame", [environment["ffmpeg"], "-nostdin", "-v", "error", "-y", "-ss", "0", "-i", source["local_path"],
                                         "-frames:v", "1", "-update", "1", frame])
        code = ("import json,math,sys,time; from pathlib import Path; import torch; torch.set_num_threads(4); "
                "from quickcut.encoder import make_encoder; t=time.monotonic(); e=make_encoder('openclip'); "
                "v=e.encode_image(Path(sys.argv[1]).read_bytes()); "
                "assert len(v)>0 and all(math.isfinite(x) for x in v); "
                "print(json.dumps({'scope':'smoke only','profile':e.profile(),'embedding_dimension':len(v),"
                "'finite':True,'l2_norm':sum(x*x for x in v)**0.5,'elapsed_seconds':time.monotonic()-t,"
                "'queries_encoded':0,'rankings_run':0,'formal_evaluation':False}))")
        stdout, stderr, code_return = self.run("single-image-smoke", [self.python, "-c", code, frame], env=config["environment"], check=False)
        result = {"status": "passed" if code_return == 0 else "failed", "scope": "smoke only", "returncode": code_return,
                  "frame_sha256": digest(frame), "stderr": stderr, "at": now()}
        if code_return == 0:
            result.update(json.loads(stdout))
        dump(self.root / "smoke.json", result)

    def preflight(self):
        checks, blockers = {}, []
        for kind, expected_count in [("model", 7), ("media", 7)]:
            specs = load(self.root / f"{kind}-manifest.json", [])
            files = [{"path": s["local_path"], "verified": valid(s["local_path"], s["bytes"], s["sha256"])} for s in specs]
            ready = len(files) == expected_count and all(f["verified"] for f in files)
            checks[kind] = {"ready": ready, "files": files}
            if not ready:
                blockers.append(f"{kind}_missing_or_unverified")
        environment = load(self.root / "environment.json", {})
        environment_ready = environment.get("status") == "ready" and self.python.exists()
        current_packages = {}
        if environment_ready:
            expected = load(self.root / "pip-resolution.json", {}).get("install", [])
            pins = {i["metadata"]["name"]: i["metadata"]["version"] for i in expected}
            code = ("import json,sys; from importlib.metadata import version; "
                    "print(json.dumps({'isolated':sys.prefix!=sys.base_prefix,'version':sys.version.split()[0],"
                    "'packages':{n:version(n) for n in json.loads(sys.argv[1])}}))")
            stdout, _, returncode = self.run("preflight-current-environment", [self.python, "-I", "-B", "-c", code, json.dumps(list(pins))], check=False)
            current_packages = json.loads(stdout) if returncode == 0 else {}
            environment_ready = bool(pins) and current_packages.get("isolated") is True and current_packages.get("version") == "3.13.12" and current_packages.get("packages") == pins
        checks["environment"] = {"ready": environment_ready, "python": str(self.python), "current": current_packages}
        if not checks["environment"]["ready"]:
            blockers.append("environment_not_ready")
        media = load(self.root / "media-validation.json", {}).get("videos", [])
        manifest = load(self.root / "media-manifest.json", [])
        # 既有 schema 用 source_key 表示 source_id；历史解码只对相同字节有效。
        reasons, bound = [], []
        source_ids, paths = set(), set()
        if len(manifest) != 7 or len(media) != 7:
            reasons.append("expected_exactly_seven_current_sources_and_decode_records")
        for source in manifest:
            source_id = source.get("source_key")
            path = str(Path(source["local_path"]).resolve())
            if not source_id or source_id in source_ids or path in paths:
                reasons.append(f"duplicate_or_missing_source_identity:{source_id}")
                continue
            source_ids.add(source_id)
            paths.add(path)
            records = [m for m in media if m.get("source_key") == source_id]
            if len(records) != 1:
                reasons.append(f"decode_record_not_unique:{source_id}")
                continue
            record = records[0]
            if (not record.get("path") or str(Path(record["path"]).resolve()) != path
                    or record.get("sha256") != source.get("sha256")
                    or record.get("bytes") != source.get("bytes")):
                reasons.append(f"decode_identity_mismatch:{source_id}")
                continue
            try:
                current_valid = valid(path, source["bytes"], source["sha256"])
            except OSError:
                current_valid = False
            if not current_valid:
                reasons.append(f"current_media_bytes_unverified:{source_id}")
                continue
            duration = record.get("duration_seconds")
            if (record.get("status") != "verified" or isinstance(duration, bool)
                    or not isinstance(duration, (int, float)) or not 0 < duration < float("inf")):
                reasons.append(f"decode_status_or_duration_invalid:{source_id}")
                continue
            bound.append({"source_id": source_id, "path": path, "sha256": source["sha256"],
                          "bytes": source["bytes"], "duration_seconds": duration})
        decoded_ready = not reasons and len(bound) == 7
        checks["decoded_media"] = {"ready": decoded_ready, "reasons": reasons,
                                   "identity_field": "source_key", "current_byte_verified_records": bound}
        if not decoded_ready:
            blockers.append("media_decode_not_verified")
        long_ready = decoded_ready and any(m["duration_seconds"] >= 300 for m in bound)
        checks["long_original"] = {"ready": long_ready,
                                   "threshold_seconds": 300, "concatenation_performed": False,
                                   "reasons": reasons or ([] if long_ready else ["no_current_verified_original_at_least_300_seconds"]),
                                   "durations_seconds": [m["duration_seconds"] for m in bound]}
        if not checks["long_original"]["ready"]:
            blockers.append("no_verified_5min_original")
        inputs = self.root.parent / "inputs"
        evidence = []
        for p in sorted(inputs.rglob("*")):
            if p.is_file() and (p.name in {"review-confirmation.json", "B-reviewed-labels.json", "user-study-records.csv"} or "intervals-A" in p.name):
                item = {"path": str(p), "bytes": p.stat().st_size, "sha256": digest(p)}
                if p.suffix == ".csv":
                    with p.open(encoding="utf-8-sig", newline="") as stream:
                        item["data_rows"] = len(list(csv.DictReader(stream)))
                evidence.append(item)
        checks["ground_truth"] = {"ready": False, "reason": "附件 B 不是独立人工，A 缺失；须两名独立人工完成并裁决、人类冻结后另行核验。现有标签不作为真值。", "evidence": evidence}
        checks["user_data"] = {"ready": False, "reason": "现有 CSV 仅记录行数，不将模板或自动生成记录当作真实参与者研究；等待真人数据及人工审核"}
        checks["protocol_freeze"] = {"ready": False, "proposal": str(self.root / "preregistered-proposal.json"), "reason": "NLLB-CLIP 相对 MobileCLIP 的偏离尚未正式冻结"}
        checks["smoke"] = load(self.root / "smoke.json", {"status": "not_run"})
        blockers += ["independent_human_ground_truth_not_frozen", "real_user_study_data_not_verified", "model_protocol_deviation_not_frozen"]
        result = {"at": now(), "experiment_id": "QC-MF-001", "status": "blocked", "formal_run_allowed": False,
                  "ranking_executed": False, "checks": checks, "blockers": blockers,
                  "policy": "此程序仅准备和核验；不存在正式排名执行入口，也不接受简单布尔开关解除人工冻结。"}
        dump(self.root / "preflight.json", result)
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["environment", "media", "model", "inspect-media", "smoke", "preflight", "formal-run"])
    parser.add_argument("--runtime-root", type=Path, default=RUNTIME)
    args = parser.parse_args(argv)
    runtime = Runtime(args.runtime_root)
    start = time.monotonic()
    try:
        if args.command == "environment":
            runtime.environment()
        elif args.command in {"media", "model"}:
            runtime.assets(args.command)
        elif args.command == "inspect-media":
            runtime.inspect_media()
        elif args.command == "smoke":
            runtime.smoke()
        result = runtime.preflight()
        print(json.dumps({"status": result["status"], "blockers": result["blockers"]}, ensure_ascii=False))
        return 2 if args.command in {"formal-run", "preflight"} else 0
    except Exception as exc:
        runtime.record({"kind": "stage_error", "stage": args.command, "error": str(exc)})
        runtime.preflight()
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        runtime.record({"kind": "stage_complete", "stage": args.command, "elapsed_seconds": round(time.monotonic() - start, 3)})


if __name__ == "__main__":
    raise SystemExit(main())
