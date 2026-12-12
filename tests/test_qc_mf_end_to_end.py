"""端到端机制的合成测试；不产生真实生成器或 CLIP 实验结论。"""
import copy
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from scripts import qc_mf_end_to_end as batch


def seal(config):
    config["frozen_sha256"] = batch.canonical_hash({k: v for k, v in config.items() if k != "frozen_sha256"})
    return config


def config_for(tmp_path):
    source = tmp_path / "synthetic-source.bin"
    source.write_bytes(b"explicit synthetic source; not a real 5min video")
    command = ["{python}", "-m", "quickcut.cli", "basic", "{source}", "{instruction}",
               "--encoder", "openclip", "--planner", "ollama", "--asr", "none", "--duration", "10",
               "--render", "--output", "{output}", "--timeline", "{task_dir}/timeline.json",
               "--cache-dir", "{task_dir}/cache"]
    return seal({"status": "frozen", "source": {"status": "original_single_source", "concatenated": False,
                "path": str(source), "sha256": batch.file_identity(source)["sha256"]},
                "instructions": [{"id": f"synthetic-{i}", "instruction": f"synthetic query {i}; $(no-shell)"} for i in range(3)],
                "arms": {name: {"sampling": {"frame_count": count, "aggregation": "max"}, "command": command[:], "env": {}}
                         for name, count in zip(batch.ARMS, (1, 5))},
                "protocol": {"encoder": "openclip"}, "python": sys.executable,
                "ffmpeg": "synthetic-ffmpeg", "ffprobe": "synthetic-ffprobe",
                "timeout_seconds": 30, "score_frame_count": 4})


def mock_preflight(monkeypatch):
    encoder = object()
    monkeypatch.setattr(batch, "validate_generator", lambda *a: None)
    monkeypatch.setattr(batch, "probe_video", lambda *a, **k: {"duration_seconds": 300 if k.get("source") else 10,
                        "video_duration_seconds": 300 if k.get("source") else 10, "fully_decoded": True})
    monkeypatch.setattr(batch, "model_inventory", lambda *a: {"synthetic": True})
    monkeypatch.setattr(batch, "load_formal_encoder", lambda *a: (encoder, {"synthetic": True}))
    monkeypatch.setattr(batch, "encoder_identity", lambda *a: {"synthetic": True})
    monkeypatch.setattr(batch, "clip_score", lambda *a: {"cosine_mean": 0.25, "synthetic": True})
    return encoder


def test_pending_keeps_all_six_planned_and_null_metrics(tmp_path):
    result = batch.run_batch({"status": "pending", "source": None, "instructions": []}, tmp_path / "pending")
    assert result["status"] == "blocked" and result["metrics"] is None
    assert result["counts"] == {"planned": 6, "attempted": 0, "success": 0, "failure": 0, "blocked": 6}
    assert all(row["clip"] is None and row["elapsed_seconds"] is None and row["error"] for row in result["trials"])
    assert json.loads((tmp_path / "pending/results.json").read_text()) == result
    with pytest.raises(FileExistsError):
        batch.run_batch({}, tmp_path / "pending")


@pytest.mark.parametrize("change", ["hash", "query", "duplicate", "short_list", "concat", "arms_env", "arms_command",
                                    "sampling", "auto", "shell", "zero_frames", "timeout", "query_path"])
def test_invalid_configuration_rejected_before_execution(tmp_path, monkeypatch, change):
    config = config_for(tmp_path)
    if change == "hash":
        config["frozen_sha256"] = "wrong"
    elif change == "query":
        config["instructions"][0]["instruction"] = None
    elif change == "duplicate":
        config["instructions"][1]["id"] = config["instructions"][0]["id"]
    elif change == "short_list":
        config["instructions"].pop()
    elif change == "concat":
        config["source"]["concatenated"] = True
    elif change == "arms_env":
        config["arms"]["multi_frame"]["env"]["OTHER"] = "different"
    elif change == "arms_command":
        config["arms"]["multi_frame"]["command"].append("--different")
    elif change == "sampling":
        config["arms"]["multi_frame"]["sampling"]["aggregation"] = "mean"
    elif change == "auto":
        for arm in config["arms"].values():
            arm["env"]["QUICKCUT_ENCODER"] = "auto"
    elif change == "shell":
        for arm in config["arms"].values():
            arm["command"] = "echo fake"
    elif change == "zero_frames":
        config["score_frame_count"] = 0
    elif change == "timeout":
        config["timeout_seconds"] = -1
    else:
        config["instructions"][0]["id"] = "../../escape"
    if change != "hash":
        seal(config)
    monkeypatch.setattr(batch.subprocess, "run", lambda *a, **k: pytest.fail("invalid config must not execute"))
    result = batch.run_batch(config, tmp_path / "rejected")
    assert result["status"] == "blocked" and result["counts"]["attempted"] == 0


def test_real_production_cli_supports_sampling(tmp_path):
    config = config_for(tmp_path)
    batch.validate_generator(config["arms"]["single_frame"], sys.executable)


def test_unrecognized_generator_rejected(tmp_path):
    config = config_for(tmp_path)
    arm = config["arms"]["single_frame"]
    arm["command"] = ["ffmpeg", "-f", "lavfi", "fake"]
    with pytest.raises(ValueError, match="README CLI"):
        batch.validate_generator(arm, sys.executable)


@pytest.mark.parametrize("failed", [None, "exit", "timeout", "missing_output", "invalid_duration", "state_drift", "model_files", "score"])
def test_six_tasks_isolated_and_failure_retained(tmp_path, monkeypatch, failed):
    config = config_for(tmp_path)
    mock_preflight(monkeypatch)
    calls = []

    def generator(argv, **kwargs):
        assert kwargs["shell"] is False
        assert kwargs["cwd"].is_dir()
        assert argv[5].endswith("; $(no-shell)")
        calls.append((argv[:], kwargs["cwd"], kwargs["env"].copy()))
        if len(calls) == 1 and failed == "timeout":
            raise subprocess.TimeoutExpired(argv, 30)
        if len(calls) == 1 and failed == "exit":
            return SimpleNamespace(returncode=7)
        if not (len(calls) == 1 and failed == "missing_output"):
            Path(argv[argv.index("--output") + 1]).write_bytes(b"explicit synthetic output")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(batch.subprocess, "run", generator)
    if failed == "invalid_duration":
        def bad_probe(*args, **kwargs):
            if not kwargs.get("source") and len(calls) == 1:
                raise ValueError("output duration outside 5-15s")
            return {"duration_seconds": 10, "video_duration_seconds": 10, "fully_decoded": True}
        monkeypatch.setattr(batch, "probe_video", bad_probe)
    if failed in {"state_drift", "model_files"}:
        def drifting(*args):
            return {"synthetic": len(calls) != 1}
        monkeypatch.setattr(batch, "encoder_identity" if failed == "state_drift" else "model_inventory", drifting)
    if failed == "score":
        def bad_score(*args):
            if len(calls) == 1:
                raise RuntimeError("CLIP failed; no fallback")
            return {"cosine_mean": 0.25}
        monkeypatch.setattr(batch, "clip_score", bad_score)
    result = batch.run_batch(config, tmp_path / "run")
    assert len(result["trials"]) == 6
    assert len({cwd for _, cwd, _ in calls}) == len(calls)
    assert all(env == calls[0][2] for _, _, env in calls)
    for argv, _, _ in calls:
        assert argv[-4:] in (["--visual-frame-count", "1", "--visual-frame-aggregation", "max"],
                              ["--visual-frame-count", "5", "--visual-frame-aggregation", "max"])
    if failed is None:
        assert result["status"] == "success"
        assert result["counts"] == {"planned": 6, "attempted": 6, "success": 6, "failure": 0, "blocked": 0}
    else:
        assert result["status"] == "incomplete" and result["metrics"] is None
        assert result["trials"][0]["failure"] and result["trials"][0]["clip"] is None
        assert result["trials"][0]["elapsed_seconds"] >= 0
        if failed in {"state_drift", "model_files"}:
            assert result["counts"]["attempted"] == 1 and result["counts"]["blocked"] == 5
        else:
            assert result["counts"]["attempted"] == 6 and result["counts"]["success"] == 5


def test_uniform_cosine_mean_same_query(monkeypatch):
    calls = []
    texts = []
    encoder = SimpleNamespace(encode_text=lambda q: texts.append(q) or [1.0, 0.0],
                              encode_image=lambda frame: [3.0, 4.0])
    def decode(argv, timeout):
        calls.append(argv)
        return SimpleNamespace(stdout=b"explicit synthetic frame", stderr=b"")
    monkeypatch.setattr(batch, "checked_run", decode)
    score = batch.clip_score(encoder, "same frozen instruction", Path("synthetic.mp4"), 10, 4, "ffmpeg", 30)
    assert texts == ["same frozen instruction"]
    assert score["positions_seconds"] == [1.25, 3.75, 6.25, 8.75]
    assert score["cosine_mean"] == pytest.approx(0.6)
    assert not score["independent_quality_metric"]
    assert len(calls) == score["frame_count"] == 4


@pytest.mark.parametrize("embedding", [[0, 0], [float("nan"), 1], [1, 2, 3]])
def test_score_rejects_invalid_embedding(monkeypatch, embedding):
    encoder = SimpleNamespace(encode_text=lambda q: [1, 0], encode_image=lambda frame: embedding)
    monkeypatch.setattr(batch, "checked_run", lambda *a: SimpleNamespace(stdout=b"synthetic", stderr=b""))
    with pytest.raises(ValueError):
        batch.clip_score(encoder, "same", Path("synthetic.mp4"), 10, 2, "ffmpeg", 30)


@pytest.mark.parametrize("duration", [4.999, 15.001, float("inf")])
def test_probe_rejects_out_of_range_before_decode(monkeypatch, duration):
    monkeypatch.setattr(batch, "checked_run", lambda *a: SimpleNamespace(stderr=b"", stdout=json.dumps({
        "format": {"duration": duration}, "streams": [{"codec_type": "video", "duration": duration}]}).encode()))
    with pytest.raises(ValueError, match="outside"):
        batch.probe_video(Path("synthetic.mp4"), "ffprobe", "ffmpeg", 30)


def test_real_ffmpeg_probe_decode_and_short_source_rejection(tmp_path):
    import os
    ffmpeg = os.environ["QUICKCUT_FFMPEG"]
    ffprobe = os.environ["QUICKCUT_FFPROBE"]
    video = tmp_path / "explicit-synthetic-6s.mp4"
    subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=32x32:rate=5", "-t", "6", "-an", "-c:v", "libx264", str(video)],
                   check=True, capture_output=True, timeout=30, shell=False)
    media = batch.probe_video(video, ffprobe, ffmpeg, 30)
    assert media["duration_seconds"] == pytest.approx(6) and media["fully_decoded"]
    with pytest.raises(ValueError, match="source duration outside 295-305"):
        batch.probe_video(video, ffprobe, ffmpeg, 30, source=True)
    seen = []
    encoder = SimpleNamespace(encode_text=lambda text: [1.0, 0.0],
                              encode_image=lambda frame: seen.append(frame) or [1.0, 0.0])
    score = batch.clip_score(encoder, "explicit synthetic scoring stub", video, 6, 3, ffmpeg, 30)
    assert score["positions_seconds"] == [1, 3, 5]
    assert len(seen) == 3 and all(frame.startswith(b"P6") for frame in seen)
    video.write_bytes(b"deliberately corrupt media")
    with pytest.raises(ValueError, match="command failed"):
        batch.probe_video(video, ffprobe, ffmpeg, 30)


def test_probe_rejects_undecodable_output(monkeypatch):
    def fake_run(argv, timeout):
        if argv[0] == "ffprobe":
            return SimpleNamespace(stderr=b"", stdout=b'{"format":{"duration":"10"},"streams":[{"codec_type":"video","duration":"10"}]}')
        raise ValueError("decode failed")
    monkeypatch.setattr(batch, "checked_run", fake_run)
    with pytest.raises(ValueError, match="decode failed"):
        batch.probe_video(Path("synthetic.mp4"), "ffprobe", "ffmpeg", 30)
