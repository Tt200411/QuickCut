"""真实短源六片实验；不使用参考标签，不替代真人验收。"""
from __future__ import annotations
import argparse
import csv
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import traceback

TASKS = [
    ("Task01", "剪一段10秒静音短片，突出从观景台眺望远处群山的开阔全景。"),
    ("Task02", "剪一段10秒静音短片，突出绿色森林覆盖山坡的画面。"),
    ("Task03", "剪一段10秒静音短片，突出草坡与远处山峰同框的自然景色。"),
]
MAPPING = {"Task01": {"X": 1, "Y": 5}, "Task02": {"X": 5, "Y": 1}, "Task03": {"X": 1, "Y": 5}}


def dump(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def documents(basic, identifier, source_hash, source_duration):
    from quickcut.timeline import compile_timeline, _ref
    def envelope(kind, name):
        return dict(kind=kind, schema_version="0.1.0", document_id=name, project_id=identifier,
                    revision=1, fixtures_only=False, inputs=[])
    brief = envelope("Brief", "brief")
    duration = sum(round(item.duration * 1e6) for item in basic.items)
    brief.update(requirements={"target_duration_us": duration}, constraints={"preserve_source_audio": False})
    manifest = envelope("AssetManifest", "manifest")
    manifest["assets"] = [dict(asset_id="source", revision=1, media_kind="video", uri="source.webm",
        duration_us=round(source_duration * 1e6), content_hash="sha256:" + source_hash, audio={"present": True})]
    manifest["segments"] = [dict(segment_id=f"segment-{i:02}", asset_id="source", asset_revision=1,
        source_range_us={"begin": round(item.start * 1e6), "end": round(item.end * 1e6)})
        for i, item in enumerate(basic.items)]
    story = envelope("StoryPlan", "story")
    story.update(status="ready_for_edit", unresolved_gaps=[], inputs=[_ref(manifest), _ref(brief)],
        narration_cues=[], beats=[dict(beat_id="beat", order=1, duration_budget_us=duration, cue_ids=[],
        shots=[dict(segment_id=seg["segment_id"], role="source", suggested_duration_us=
            seg["source_range_us"]["end"] - seg["source_range_us"]["begin"]) for seg in manifest["segments"]])])
    voice = envelope("VoicePackage", "voice")
    voice.update(status="ready", mode="measure", errors=[], inputs=[_ref(story)], assets=[], cues=[],
                 measurement_source="empty_no_narration", note="无旁白，空资产与空cue；未运行TTS")
    timeline = compile_timeline(brief, manifest, story, voice,
        output={"width": 1280, "height": 720, "fps": {"numerator": 30, "denominator": 1}, "sample_rate": 48000})
    return timeline, manifest, voice


def portable_package(package):
    """重建中性相对路径草稿；安装时仍需生产安装器生成本机绝对路径。"""
    from quickcut import export, jianying
    report, timeline, resources = export.verify_package(package)
    content, meta = jianying.build_draft(timeline, resources, Path("draft"), name=report["draft_name"],
        draft_id=report["draft_id"], target_version=report["target"]["version"])
    dump(package / "draft/draft_info.json", content)
    dump(package / "draft/draft_meta_info.json", meta)
    for entry in report["files"]:
        path = package / entry["uri"]
        entry.update(content_hash="sha256:" + sha(path), size_bytes=path.stat().st_size)
    report["portability"] = "相对路径中性传输草稿；必须用 install_jianying_draft 重定位后在剪映打开"
    dump(package / "export-manifest.json", report)
    export.verify_package(package)
    native = json.loads((package / "draft/draft_info.json").read_text())
    for media in native["materials"]["videos"]:
        assert (package / media["path"]).is_file()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--experiment", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source-path", type=Path, default=None,
                        help="Optional explicit source video; used for clearly labelled synthetic mock batches.")
    parser.add_argument("--scope-label", default="short-source preliminary",
                        help="Scope written into fixed-config.json; mock runs must label themselves explicitly.")
    parser.add_argument("--formal-five-minute-source", action="store_true",
                        help="Set only when the real single source satisfies the five-minute protocol.")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    experiment, out = args.experiment.resolve(), args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if (out / "results.json").exists():
        raise FileExistsError("拒绝覆盖既有实验结果；请使用新输出目录")
    config_source = experiment / "runs/c-retrieval-complete-20261212/preregistered-config.json"
    config = json.loads(config_source.read_text())
    os.environ.update(config["environment"])
    if args.source_path is not None:
        source = args.source_path.resolve()
        assert source.is_file(), f"source not found: {source}"
    else:
        sources = json.loads((experiment / "runtime/media-manifest.json").read_text())
        media = next(row for row in sources if Path(row["local_path"]).name == "long-01-mandarin-park-guide.webm")
        source = Path(media["local_path"])
        assert sha(source) == media["sha256"]
    project = out / "private-runtime/project"
    project.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, project / "source.webm")
    private = out / "reviewer-only"
    plan = {"scope": args.scope_label, "formal_five_minute_source": bool(args.formal_five_minute_source),
        "formal_evaluation": False, "protocol_formally_frozen": False,
        "model_protocol": "NLLB-CLIP proposal，非正式MobileCLIP-S2冻结协议",
        "tasks": dict(TASKS), "arms": [1, 5], "window_seconds": 3, "aggregation": "max",
        "sampling": "bin_midpoints_v1，生产core三位小数秒", "planner": "deterministic", "asr": "none",
        "duration_target_seconds": 10, "audio": "静音；无TTS，不生成虚构旁白", "color": "无滤镜",
        "render": "EditTimeline生产预览器，1280x720/30fps，硬切",
        "clip_score": {"frames": 8, "timestamps": "round(duration*(i+0.5)/8,3), i=0..7",
            "aggregation": "逐帧实际NLLB cosine算术平均", "query": "原始完整中文指令，不加10 seconds",
            "limitation": "与检索共享编码器，只是辅助一致性分数，不是独立质量验证"},
        "source": {"name": source.name, "sha256": sha(source), "size_bytes": source.stat().st_size},
        "selection": ("显式提供的合成mock源片；仅联调，不是真实素材" if args.source_path is not None
                      else "最长授权单原片；三任务在模型运行前固定；不读取GT，不按结果改指令"),
        "basic_query_suffix": "生产basic追加 10 seconds；与40query不扩写协议不同，单独报告"}
    dump(out / "fixed-config.json", plan)
    dump(private / "blind-mapping.json", MAPPING)
    rows = [dict(task=t, variant=v, frame_count=MAPPING[t][v], planned=True, attempted=False,
                 success=False, error=None) for t, _ in TASKS for v in ("X", "Y")]
    dump(private / "task-status.json", rows)
    commands = []
    real_run = subprocess.run
    def recorded_run(cmd, *a, **kw):
        start = time.perf_counter()
        entry = {"argv": [str(x) for x in cmd] if isinstance(cmd, (list, tuple)) else str(cmd)}
        try:
            result = real_run(cmd, *a, **kw)
            entry["returncode"] = result.returncode
            return result
        except Exception as exc:
            entry["error"] = str(exc)
            raise
        finally:
            entry["seconds"] = time.perf_counter() - start
            commands.append(entry)
    subprocess.run = recorded_run
    total = time.perf_counter()
    import torch
    import open_clip
    from quickcut import core, export, timeline_preview
    from quickcut.encoder import make_encoder, cosine
    from quickcut.story import build_basic_vlog
    torch.set_num_threads(4)
    torch.manual_seed(0)
    start = time.perf_counter()
    encoder = make_encoder("openclip")
    incompatible = open_clip.load_checkpoint(encoder._model, os.environ["QUICKCUT_CLIP_PRETRAINED"], strict=True)
    assert not incompatible.missing_keys and not incompatible.unexpected_keys
    load_seconds = time.perf_counter() - start
    source_duration = core.probe_video(source)["duration"]
    plan["source"]["duration_seconds"] = source_duration
    dump(out / "fixed-config.json", plan)
    indexes, index_times = {}, {}
    for count in (1, 5):
        start = time.perf_counter()
        indexes[count] = core.build_index(source, out / "private-runtime/cache", window=3,
            encoder_mode="openclip", asr_mode="none", visual_frame_count=count, visual_frame_aggregation="max")
        index_times[str(count)] = time.perf_counter() - start
        dump(private / f"index-{count}.json", indexes[count].to_dict())
    score_rows = []
    for row in rows:
        started = time.perf_counter()
        row["attempted"] = True
        row["stages_seconds"] = {}
        destination = out / "anonymous" / row["task"] / row["variant"]
        destination.mkdir(parents=True, exist_ok=True)
        evidence = private / row["task"] / row["variant"]
        query = dict(TASKS)[row["task"]]
        try:
            start = time.perf_counter()
            basic = build_basic_vlog(indexes[row["frame_count"]], query, duration=10,
                encoder_mode="openclip", planner="deterministic")
            row["stages_seconds"]["planning"] = time.perf_counter() - start
            dump(evidence / "basic-timeline.json", basic.to_dict())
            row["selection_fallback"] = basic.visual_sampling.get("selection_fallback")
            timeline, manifest, voice = documents(basic, row["task"] + "-" + row["variant"], sha(source), source_duration)
            dump(destination / "timeline.json", timeline)
            start = time.perf_counter()
            report = timeline_preview.render_timeline_preview(timeline, manifest, voice, project, destination / "video.mp4")
            row["stages_seconds"]["render"] = time.perf_counter() - start
            dump(evidence / "render-report.json", report)
            # 预览器输出的本地路径报告不进入参与者目录。
            for report_file in destination.glob("*.preview.json"):
                report_file.unlink()
            start = time.perf_counter()
            exported = export.export_project(timeline, manifest, voice, project, destination / "editor", name=row["task"] + "-" + row["variant"])
            portable_package(destination / "editor")
            row["stages_seconds"]["export_and_verify"] = time.perf_counter() - start
            row["editor_validation"] = exported["validation"]
            start = time.perf_counter()
            video = destination / "video.mp4"
            probe = json.loads(subprocess.run([os.environ["QUICKCUT_FFPROBE"], "-v", "error", "-show_format", "-show_streams", "-of", "json", str(video)], check=True, capture_output=True).stdout)
            duration = float(probe["format"]["duration"])
            assert 5 <= duration <= 15
            subprocess.run([os.environ["QUICKCUT_FFMPEG"], "-v", "error", "-xerror", "-err_detect", "explode", "-i", str(video), "-f", "null", "-"], check=True, capture_output=True)
            row.update(duration_seconds=duration, full_decode="passed", sha256=sha(video), size_bytes=video.stat().st_size)
            dump(evidence / "ffprobe.json", probe)
            row["stages_seconds"]["probe_decode_hash"] = time.perf_counter() - start
            start = time.perf_counter()
            text_vector = encoder.encode_text(query)
            features = []
            for i in range(8):
                timestamp = round(duration * (i + .5) / 8, 3)
                frame = core.extract_keyframe(video, timestamp)
                vector = encoder.encode_image(frame)
                score = float(cosine(vector, text_vector))
                frame_record = dict(task=row["task"], variant=row["variant"], frame_count=row["frame_count"],
                    sample=i, timestamp_seconds=timestamp, cosine=score, ppm_sha256=hashlib.sha256(frame).hexdigest())
                score_rows.append(frame_record)
                features.append({**frame_record, "image_embedding": vector})
            row["clip_cosine_mean"] = sum(f["cosine"] for f in features) / 8
            dump(evidence / "score-features.json", {"text_embedding": text_vector, "frames": features})
            row["stages_seconds"]["clip_scoring"] = time.perf_counter() - start
            row["success"] = True
        except Exception as exc:
            row["error"] = f"{type(exc).__name__}: {exc}"
            dump(evidence / "error.json", {"error": row["error"], "traceback": traceback.format_exc()})
        row["total_seconds"] = time.perf_counter() - started
        dump(private / "task-status.json", rows)
        print(json.dumps(row, ensure_ascii=False), flush=True)
    results = {"scope": args.scope_label, "planned": 6, "attempted": sum(r["attempted"] for r in rows),
        "success": sum(r["success"] for r in rows), "errors": sum(r["error"] is not None for r in rows),
        "total_wall_seconds": time.perf_counter() - total, "model_load_seconds": load_seconds,
        "index_seconds": index_times, "model_profile": encoder.profile(), "rows": rows,
        "strict_load": {"missing_keys": list(incompatible.missing_keys), "unexpected_keys": list(incompatible.unexpected_keys)},
        "shared_index_cost": "每臂只建一次索引，三任务共享；逐片total不含模型加载与索引，整体墙钟包含"}
    dump(out / "results.json", results)
    dump(private / "commands.json", commands)
    with (private / "clip-frame-scores.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(score_rows[0]) if score_rows else ["task"])
        writer.writeheader()
        writer.writerows(score_rows)
    if args.source_path is None:
        assert sha(source) == media["sha256"]
    else:
        assert sha(source) == sha(out / "private-runtime/project/source.webm")
    assert results["success"] == 6, "存在未成功任务，见真实错误记录"


if __name__ == "__main__":
    main()
