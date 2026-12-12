"""QC-MF-001：冻结三条指令 × 两臂，失败保留分母，禁止替代生成器和评分回退。

运行：python scripts/qc_mf_end_to_end.py --config CONFIG --output-dir NEW_DIRECTORY
配置的 frozen_sha256 是去掉该字段后整个 JSON 的 canonical_hash。
生产 basic CLI 支持单帧/五帧分箱中点与逐帧 max；预检仍核验实际入口能力。
正式运行仍要求原片、指令及模型协议已冻结；软件支持不等于实验完成。
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from quickcut.experiment_ground_truth import (
    canonical_hash, encoder_identity, file_identity, load_formal_encoder, model_inventory,
)


ARMS = ("single_frame", "multi_frame")


def require(value, message):
    if not value:
        raise ValueError(message)


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def validate_config(config):
    require(config.get("status") == "frozen", "pending source/queries: config must be frozen")
    payload = {k: v for k, v in config.items() if k != "frozen_sha256"}
    require(config.get("frozen_sha256") == canonical_hash(payload), "frozen config hash mismatch")
    queries = config.get("instructions")
    require(isinstance(queries, list) and len(queries) == 3, "exactly three frozen instructions required")
    require(all(isinstance(q, dict) and isinstance(q.get("instruction"), str) and q["instruction"].strip()
                and re.fullmatch(r"[A-Za-z0-9_-]+", q.get("id", "")) for q in queries), "invalid instruction/id")
    require(len({q["id"] for q in queries}) == 3, "duplicate instruction id")
    source = config.get("source") or {}
    require(source.get("status") == "original_single_source" and source.get("concatenated") is False,
            "requires a declared original single source, not concatenated short clips")
    require(isinstance(source.get("path"), str) and Path(source["path"]).is_absolute(), "absolute source path required")
    require(isinstance(source.get("sha256"), str) and re.fullmatch(r"[0-9a-f]{64}", source["sha256"]), "source SHA256 required")
    require(type(config.get("score_frame_count")) is int and 1 <= config["score_frame_count"] <= 100,
            "invalid score_frame_count")
    require(type(config.get("timeout_seconds")) in (int, float)
            and math.isfinite(config["timeout_seconds"]) and config["timeout_seconds"] > 0, "invalid timeout_seconds")
    arms = config.get("arms") or {}
    require(set(arms) == set(ARMS), "exactly single_frame/multi_frame arms required")
    left, right = (arms[name] for name in ARMS)
    require(left.get("sampling") == {"frame_count": 1, "aggregation": "max"}
            and right.get("sampling") == {"frame_count": 5, "aggregation": "max"}, "sampling must be 1 vs 5, both max")
    require({k: v for k, v in left.items() if k != "sampling"}
            == {k: v for k, v in right.items() if k != "sampling"},
            "arms may differ only in sampling; command/environment drift")
    for arm in (left, right):
        argv = arm.get("command")
        require(isinstance(argv, list) and argv and all(isinstance(v, str) and v for v in argv), "command must be argv, not shell")
        env = arm.get("env", {})
        require(isinstance(env, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()), "invalid arm env")
    require(left.get("env", {}).get("QUICKCUT_ENCODER", "openclip") == "openclip", "fallback/auto forbidden")
    require(config.get("protocol", {}).get("encoder") == "openclip", "fixed OpenCLIP protocol required")
    return queries


def validate_generator(arm, python):
    """仅认可已阅读的生产 CLI；先验证真实 --help 是否提供采样参数。"""
    argv = arm["command"]
    prefix = ["{python}", "-m", "quickcut.cli", "basic", "{source}", "{instruction}"]
    require(argv[:6] == prefix, "generator must reference README CLI entry point: python -m quickcut.cli basic SOURCE INSTRUCTION")
    expected_tail = ["--encoder", "openclip", "--planner", "ollama", "--asr", "none", "--duration", "10",
                     "--render", "--output", "{output}", "--timeline", "{task_dir}/timeline.json",
                     "--cache-dir", "{task_dir}/cache"]
    require(argv[6:] == expected_tail, "generator options must pin OpenCLIP, Ollama, duration and isolated output/cache")
    help_result = subprocess.run([python, "-m", "quickcut.cli", "basic", "--help"], cwd=ROOT,
                                 capture_output=True, text=True, timeout=30, shell=False)
    require(help_result.returncode == 0, f"production CLI help failed: {help_result.stderr}")
    for flag in ("--visual-frame-count", "--visual-frame-aggregation"):
        require(flag in help_result.stdout,
                f"production quickcut basic has no {flag}; sampling cannot be controlled. "
                "quickcut.planning run consumes CandidateSet and does not render MP4; no substitute generator executed")


def checked_run(argv, timeout):
    result = subprocess.run(argv, capture_output=True, timeout=timeout, shell=False)
    require(result.returncode == 0, f"command failed ({result.returncode}): {result.stderr.decode(errors='replace')}")
    return result


def probe_video(path, ffprobe, ffmpeg, timeout, *, source=False):
    result = checked_run([ffprobe, "-v", "error", "-show_entries", "format=duration:stream=codec_type,duration",
                          "-of", "json", str(path)], timeout)
    require(not result.stderr.strip(), f"ffprobe errors: {result.stderr.decode(errors='replace')}")
    metadata = json.loads(result.stdout)
    videos = [s for s in metadata.get("streams", []) if s.get("codec_type") == "video"]
    require(len(videos) == 1, "exactly one video stream required")
    duration = float(metadata["format"]["duration"])
    video_duration = float(videos[0]["duration"])
    low, high = (295, 305) if source else (5, 15)
    require(all(math.isfinite(d) and low <= d <= high for d in (duration, video_duration)),
            f"{'source' if source else 'output'} duration outside {low}-{high}s: format={duration}, video={video_duration}")
    decoded = checked_run([ffmpeg, "-nostdin", "-v", "error", "-xerror", "-i", str(path),
                           "-map", "0:v:0", "-f", "null", "-"], timeout)
    require(not decoded.stderr.strip(), f"decode errors: {decoded.stderr.decode(errors='replace')}")
    return {"duration_seconds": duration, "video_duration_seconds": video_duration, "fully_decoded": True}


def clip_score(instance, query, path, duration, count, ffmpeg, timeout):
    """固定 encoder、同一 instruction；均匀区间中点，余弦逐帧均值。"""
    positions = [(i + 0.5) * duration / count for i in range(count)]
    text = instance.encode_text(query)

    def vector(values):
        require(bool(values) and all(math.isfinite(v) for v in values), "invalid CLIP embedding")
        norm = math.sqrt(sum(v * v for v in values))
        require(norm > 0, "zero CLIP embedding")
        return norm

    text_norm = vector(text)
    scores = []
    for position in positions:
        frame = checked_run([ffmpeg, "-nostdin", "-v", "error", "-xerror", "-i", str(path), "-ss", f"{position:.9f}",
                             "-frames:v", "1", "-f", "image2pipe", "-vcodec", "ppm", "-"], timeout)
        require(bool(frame.stdout) and not frame.stderr.strip(), "cannot decode requested score frame")
        image = instance.encode_image(frame.stdout)
        require(len(image) == len(text), "CLIP embedding dimension mismatch")
        score = sum(a * b for a, b in zip(text, image)) / (text_norm * vector(image))
        require(math.isfinite(score), "non-finite cosine")
        scores.append(score)
    return {"cosine_mean": sum(scores) / count, "frame_count": count, "positions_seconds": positions,
            "sampling": "uniform_bin_midpoints", "frame_cosines": scores,
            "role": "auxiliary_non_independent_same_encoder", "independent_quality_metric": False}


def run_batch(config, output_dir):
    out = Path(output_dir).resolve()
    out.mkdir(parents=True, exist_ok=False)
    write_json(out / "input-config.json", config)
    queries = config.get("instructions") or []
    rows = [{"task_id": f"q{i + 1}-{arm}", "instruction_id": queries[i].get("id") if i < len(queries) and isinstance(queries[i], dict) else None,
             "arm": arm, "planned": True, "attempted": False, "success": False, "failure": False,
             "status": "blocked", "elapsed_seconds": None, "generation_seconds": None,
             "error": None, "argv": None, "output": None, "media": None, "clip": None}
            for i in range(3) for arm in ARMS]
    report = {"experiment_id": "QC-MF-001", "status": "blocked", "trials": rows,
              "metrics": None, "errors": [], "encoder_identity": None,
              "source_duration_policy_seconds": [295, 305],
              "source_provenance_limit": "hash and duration verified; original-source declaration is not independently authenticated"}
    encoder = identity = inventory = source_identity = None
    try:
        queries = validate_config(config)
        python = config.get("python") or sys.executable
        require(Path(python).is_absolute() and Path(python).is_file(), "absolute Python executable required")
        validate_generator(config["arms"][ARMS[0]], python)
        source = Path(config["source"]["path"]).resolve(strict=True)
        source_identity = file_identity(source)
        require(source_identity["sha256"] == config["source"]["sha256"], "source hash mismatch")
        report["source"] = {"path": str(source), **source_identity,
                            **probe_video(source, config["ffprobe"], config["ffmpeg"], config["timeout_seconds"], source=True)}
        # 父进程评分与子进程生成共用同一份模型环境，禁止两臂覆盖它。
        env = {**os.environ, **config["arms"][ARMS[0]].get("env", {}), "QUICKCUT_ENCODER": "openclip"}
        for key in ("QUICKCUT_CLIP_MODEL", "QUICKCUT_CLIP_PRETRAINED", "QUICKCUT_CLIP_TEXT_MODEL", "QUICKCUT_CLIP_MODEL_REVISION"):
            require(env.get(key) == os.environ.get(key), f"generation/scoring environment mismatch: {key}")
        inventory = model_inventory(config["protocol"])
        encoder, identity = load_formal_encoder(config["protocol"])
        report["encoder_identity"] = identity
        report["arm_comparison"] = {"only_difference": "sampling.frame_count", "values": [1, 5], "aggregation": "max",
                                    "environment_sha256": canonical_hash(env)}
    except Exception as exc:
        report["errors"].append(f"{type(exc).__name__}: {exc}")
        for row in rows:
            row["error"] = report["errors"][0]
    else:
        for row, (query, arm_name) in zip(rows, ((q, a) for q in queries for a in ARMS)):
            arm = config["arms"][arm_name]
            task_dir = out / row["task_id"]
            task_dir.mkdir()
            video = task_dir / "output.mp4"
            row["output"] = str(video)
            started = None
            try:
                require(file_identity(source) == source_identity, "source drift before generation")
                require(model_inventory(config["protocol"]) == inventory, "model/tokenizer file drift before generation")
                require(encoder_identity(encoder, config["protocol"]) == identity, "encoder drift before generation")
                substitutions = {"python": python, "source": str(source), "instruction": query["instruction"],
                                 "output": str(video), "task_dir": str(task_dir)}
                argv = [token.format_map(substitutions) for token in arm["command"]]
                argv += ["--visual-frame-count", str(arm["sampling"]["frame_count"]),
                         "--visual-frame-aggregation", arm["sampling"]["aggregation"]]
                row["argv"] = argv
                started = time.monotonic()
                row.update(attempted=True, status="running")
                write_json(out / "results.json", report)
                with (task_dir / "generator.stdout").open("wb") as stdout, (task_dir / "generator.stderr").open("wb") as stderr:
                    completed = subprocess.run(argv, cwd=task_dir, env={**env, "PYTHONPATH": str(ROOT)},
                                               stdout=stdout, stderr=stderr, shell=False, timeout=config["timeout_seconds"])
                row["generation_seconds"] = time.monotonic() - started
                row["returncode"] = completed.returncode
                require(completed.returncode == 0, f"generator exited {completed.returncode}; see generator.stderr")
                require(video.is_file() and not video.is_symlink(), "generator did not create isolated output.mp4")
                output_identity = file_identity(video)
                media = probe_video(video, config["ffprobe"], config["ffmpeg"], config["timeout_seconds"])
                score = clip_score(encoder, query["instruction"], video, media["video_duration_seconds"],
                                   config["score_frame_count"], config["ffmpeg"], config["timeout_seconds"])
                require(file_identity(video) == output_identity, "output drift while scoring")
                require(file_identity(source) == source_identity, "source drift during generation")
                require(model_inventory(config["protocol"]) == inventory, "model/tokenizer file drift during generation")
                require(encoder_identity(encoder, config["protocol"]) == identity, "encoder drift during scoring")
                row.update(success=True, status="success", media={**media, **output_identity}, clip=score)
            except Exception as exc:
                row.update(failure=row["attempted"], status="failure" if row["attempted"] else "blocked",
                           error=f"{type(exc).__name__}: {exc}", clip=None)
            finally:
                row["elapsed_seconds"] = time.monotonic() - started if started is not None else None
                write_json(out / "results.json", report)
        report["status"] = "success" if all(r["success"] for r in rows) else "incomplete"
        if report["status"] == "success":
            report["metrics"] = {a: {"mean_clip_cosine": sum(r["clip"]["cosine_mean"] for r in rows if r["arm"] == a) / 3,
                                     "n": 3, "auxiliary_non_independent": True} for a in ARMS}
    report["counts"] = {key: sum(row[key] for row in rows) for key in ("planned", "attempted", "success", "failure")}
    report["counts"]["blocked"] = sum(row["status"] == "blocked" for row in rows)
    write_json(out / "results.json", report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--output-dir", required=True, help="新目录；每次重跑保留独立记录")
    args = parser.parse_args(argv)
    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    result = run_batch(config, args.output_dir)
    print(json.dumps({"status": result["status"], "counts": result["counts"], "errors": result["errors"]}, ensure_ascii=False))
    return 0 if result["status"] == "success" else 2


if __name__ == "__main__":
    raise SystemExit(main())
