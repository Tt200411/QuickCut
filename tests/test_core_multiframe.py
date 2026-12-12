from pathlib import Path
import json
import sys
from types import SimpleNamespace

import pytest

from quickcut import cli, core, story
from quickcut.encoder import cosine


@pytest.fixture
def source(tmp_path, monkeypatch):
    video = tmp_path / "source.mp4"
    video.touch()
    calls = []
    encoder = SimpleNamespace(name="test", profile=lambda: {"model": "test-v1"},
        encode_image=lambda data: [1., 0.] if data[-3:] == bytes([255, 0, 0]) else [0., 1.],
        score_text_image=lambda text, vector: cosine([1., 0.], vector))
    def extract(path, timestamp):
        calls.append(timestamp)
        return b"P6\n1 1\n255\n" + (bytes([255, 0, 0]) if timestamp % 6 == 0.6 else bytes([0, 255, 0]))
    monkeypatch.setattr(core, "probe_video", lambda path: {"duration": 6., "size": 0})
    monkeypatch.setattr(core, "extract_keyframe", extract)
    monkeypatch.setattr(core, "make_encoder", lambda mode=None: encoder)
    return video, tmp_path / "cache", calls, encoder


def build(source, **kwargs):
    return core.build_index(source[0], source[1], window=6, asr_mode="none", **kwargs)


def test_non_midpoint_positive_uses_score_max_not_vector_mean(source):
    single = build(source)
    multi = build(source, visual_frame_count=5)
    assert single.shots[0].frame_timestamps == [3.]
    assert multi.shots[0].frame_timestamps == [0.6, 1.8, 3., 4.2, 5.4]
    assert multi.shots[0].embedding == single.shots[0].embedding == [0., 1.]
    left = core.localize(single, "target 6 seconds", threshold=-1)
    right = core.localize(multi, "target 6 seconds", threshold=-1)
    assert left.items[0].score == 0
    assert right.items[0].score == 1
    assert right.visual_sampling["scores"][0]["frame_scores"] == [1., 0., 0., 0., 0.]
    assert right.items[0].score != pytest.approx(cosine([1., 0.], [.2, .8]))


def test_default_explicit_single_and_legacy_manifest(source):
    default = build(source)
    source[2].clear()
    explicit = build(source, visual_frame_count=1, visual_frame_aggregation="max")
    assert default == explicit and source[2] == []
    payload = default.to_dict()
    for key in ("visual_frame_count", "visual_frame_aggregation", "visual_sampling_strategy", "encoder_profile"):
        payload.pop(key)
    for shot in payload["shots"]:
        for key in ("frame_timestamps", "frame_embeddings", "frame_keyframes"):
            shot.pop(key)
    path = source[1] / "legacy.json"
    path.write_text(json.dumps(payload))
    legacy = core.load_manifest(path)
    assert legacy.visual_frame_count == 1
    assert core.localize(legacy, "target 6 seconds", threshold=-1).items[0].score == 0


def test_cache_isolated_by_sampling_model_and_missing_nonmiddle_frame(source):
    single = build(source)
    multi = build(source, visual_frame_count=5)
    assert single.index_id != multi.index_id
    source[2].clear()
    build(source, visual_frame_count=5)
    assert not source[2]
    Path(multi.shots[0].frame_keyframes[0]).unlink()
    build(source, visual_frame_count=5)
    assert len(source[2]) == 5
    source[3].profile = lambda: {"model": "test-v2"}
    newer = build(source, visual_frame_count=5)
    assert newer.index_id not in {single.index_id, multi.index_id}
    with pytest.raises(ValueError, match="encoder profile"):
        core.localize(multi, "target")


@pytest.mark.parametrize("count,aggregation", [(0, "max"), (2, "max"), (True, "max"), (1.0, "max"), (5, "mean")])
def test_invalid_api_sampling(source, count, aggregation):
    with pytest.raises(ValueError, match="visual_frame"):
        build(source, visual_frame_count=count, visual_frame_aggregation=aggregation)
    assert not source[2]


@pytest.mark.parametrize("command", ["basic", "index"])
@pytest.mark.parametrize("option,value", [("--visual-frame-count", "0"), ("--visual-frame-count", "2"),
                                        ("--visual-frame-count", "1.5"), ("--visual-frame-aggregation", "mean")])
def test_invalid_cli_sampling(monkeypatch, command, option, value):
    argv = ["quickcut", command, "missing.mp4"] + (["target"] if command == "basic" else [])
    monkeypatch.setattr(sys, "argv", argv + [option, value])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2


@pytest.mark.parametrize("count", [1, 5])
def test_basic_cli_reaches_real_index_and_story(source, monkeypatch, count):
    monkeypatch.setattr(core, "probe_video", lambda path: {"duration": 12., "size": 0})
    output = source[1].parent / "timeline.json"
    monkeypatch.setattr(sys, "argv", ["quickcut", "basic", str(source[0]), "target", "--duration", "6",
        "--asr", "none", "--cache-dir", str(source[1]), "--timeline", str(output),
        "--visual-frame-count", str(count), "--visual-frame-aggregation", "max"])
    cli.main()
    data = json.loads(output.read_text())
    assert data["visual_sampling"]["frame_count"] == count
    assert len(source[2]) == 4 * count
    assert all(len(row["frame_scores"]) == count for row in data["visual_sampling"]["scores"])
    if count == 1:
        assert data["visual_sampling"]["selection_fallback"] == "evenly_spaced_montage"


def test_incomplete_multi_embeddings_rejected(source):
    manifest = build(source, visual_frame_count=5)
    manifest.shots[0].frame_embeddings = []
    with pytest.raises(ValueError, match="Incomplete multi-frame"):
        core.localize(manifest, "target")


def test_partial_last_window_bin_midpoints(source, monkeypatch):
    monkeypatch.setattr(core, "probe_video", lambda path: {"duration": 7., "size": 0})
    manifest = build(source, visual_frame_count=5)
    assert manifest.shots[-1].frame_timestamps == [6.1, 6.3, 6.5, 6.7, 6.9]


def test_auto_asr_fallback_keeps_sampling_cache_identity(source, monkeypatch):
    def fail(path):
        raise RuntimeError("test ASR unavailable")
    monkeypatch.setattr(core, "make_asr", lambda mode: SimpleNamespace(name="none" if mode == "none" else "test-asr", transcribe=fail))
    a = core.build_index(source[0], source[1], window=6, asr_mode="auto", visual_frame_count=5)
    b = build(source, visual_frame_count=5)
    c = build(source)
    assert a.index_id == b.index_id != c.index_id
    assert a.transcript_backend == "none"
