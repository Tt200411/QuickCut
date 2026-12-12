"""合成 tmp 媒体和模型桩仅验证防护机制，不构成正式实验结果。"""
import copy

import pytest

from quickcut.experiment_ground_truth import (
    canonical_hash, encoder_identity, freeze, load_formal_encoder, media_inventory,
    model_inventory, validate_frozen, validate_inputs, validate_protocol,
)
from quickcut.retrieval_eval import _evaluate_arm, evaluate, validate_dataset
from test_experiment_ground_truth import local_freeze_inputs, rebind, strict_inputs
from test_retrieval import _production_visual_docs
from test_retrieval_eval import OrderedFrameEncoder, _dataset


def test_positive_origin_never_controls_candidate_pool():
    inputs = strict_inputs()
    other = copy.deepcopy(inputs["manifest"]["assets"][0])
    other.update(asset_id="other", origin="user", content_hash="sha256:" + "2" * 64)
    inputs["manifest"]["assets"].append(other)
    inputs["manifest"]["segments"][1]["asset_id"] = "other"
    inputs["queries"]["manifest_sha256"] = canonical_hash(inputs["manifest"])
    rebind(inputs)
    before = validate_inputs(**inputs)
    decision = inputs["adjudication"]["records"][0]
    decision["labels"]["s0"], decision["labels"]["s1"] = False, True
    after = validate_inputs(**inputs)
    assert before["queries"][0]["source_video_ids"] != after["queries"][0]["source_video_ids"]
    assert before["candidate_segment_ids"] == after["candidate_segment_ids"]
    assert before["queries"][0]["allowed_origins"] == after["queries"][0]["allowed_origins"] == ["external", "user"]


@pytest.mark.parametrize("change", ["frame_modified", "frame_missing", "source_modified", "source_missing", "checkpoint_modified"])
def test_bytes_drift_blocks_formal_before_encoder(tmp_path, monkeypatch, change):
    inputs, protocol = local_freeze_inputs(tmp_path, monkeypatch)
    bundle = freeze(**inputs, output=tmp_path / "freeze.json", project_root=tmp_path, protocol=protocol)
    target = tmp_path / ({"frame": "0-0.jpg", "source": "synthetic-source.bin", "checkpoint": "synthetic-checkpoint.bin"}[change.split("_")[0]])
    if change.endswith("missing"):
        target.unlink()
    else:
        original = target.read_bytes()
        target.write_bytes(bytes([original[0] ^ 1]) + original[1:])
    monkeypatch.setattr("quickcut.experiment_ground_truth.load_formal_encoder",
                        lambda p: pytest.fail("drift must block before model load"))
    with pytest.raises((ValueError, OSError)):
        evaluate(inputs["manifest"], bundle, project_root=tmp_path, formal=True)


@pytest.mark.parametrize("change", ["lfs_source", "lfs_frame", "escape", "symlink", "bad_hash", "missing_uri"])
def test_inventory_rejects_invalid_files(tmp_path, monkeypatch, change):
    inputs, _ = local_freeze_inputs(tmp_path, monkeypatch)
    manifest = inputs["manifest"]
    if change.startswith("lfs"):
        name = "synthetic-source.bin" if change.endswith("source") else "0-0.jpg"
        (tmp_path / name).write_bytes(b"version https://git-lfs.github.com/spec/v1\noid sha256:123\nsize 12\n")
    elif change == "escape":
        manifest["segments"][0]["keyframes"][0]["uri"] = "../outside.jpg"
    elif change == "symlink":
        (tmp_path / "0-0.jpg").unlink()
        (tmp_path / "0-0.jpg").symlink_to(tmp_path.parent / "outside.jpg")
    elif change == "bad_hash":
        manifest["assets"][0]["content_hash"] = "sha256:" + "0" * 64
    else:
        manifest["assets"][0].pop("uri")
    with pytest.raises((ValueError, OSError)):
        media_inventory(manifest, tmp_path)


@pytest.mark.parametrize("mode", ["fallback", "auto"])
def test_formal_forbids_non_openclip_even_without_bundle(tmp_path, mode):
    with pytest.raises(ValueError, match="only allows openclip"):
        evaluate({}, {}, project_root=tmp_path, formal=True, encoder=mode)


def test_missing_checkpoint_and_proposal_cannot_freeze(tmp_path, monkeypatch):
    inputs, protocol = local_freeze_inputs(tmp_path, monkeypatch)
    protocol["status"] = "proposal"
    with pytest.raises(ValueError, match="proposal"):
        freeze(**inputs, output=tmp_path / "freeze.json", project_root=tmp_path, protocol=protocol)
    protocol["status"] = "preregistered"
    (tmp_path / "synthetic-checkpoint.bin").unlink()
    with pytest.raises((ValueError, OSError)):
        freeze(**inputs, output=tmp_path / "freeze.json", project_root=tmp_path, protocol=protocol)
    assert not (tmp_path / "freeze.json").exists()


def test_model_environment_and_mock_identity_rejected(tmp_path, monkeypatch):
    inputs, protocol = local_freeze_inputs(tmp_path, monkeypatch)
    monkeypatch.setenv("QUICKCUT_CLIP_MODEL", "different-model")
    with pytest.raises(ValueError, match="environment"):
        load_formal_encoder(protocol)
    with pytest.raises(ValueError, match="fallback/mock"):
        encoder_identity(OrderedFrameEncoder(), protocol)
    from quickcut.encoder import OpenClipEncoder
    instance = object.__new__(OpenClipEncoder)
    instance.profile = lambda: {"encoder": "openclip", "model": "wrong"}
    with pytest.raises(ValueError, match="profile"):
        encoder_identity(instance, protocol)


@pytest.mark.parametrize("field,value", [("aggregation", "mean"), ("multi_frame_count", 3), ("run_order", "random"),
                                         ("repeats", True), ("query_language", ""), ("terminal_window_exceptions", ["unregistered"])])
def test_protocol_drift_rejected(tmp_path, monkeypatch, field, value):
    inputs, protocol = local_freeze_inputs(tmp_path, monkeypatch)
    protocol[field] = value
    with pytest.raises(ValueError):
        validate_protocol(protocol, inputs["manifest"])


def test_terminal_window_exception_must_be_exact(tmp_path, monkeypatch):
    inputs, protocol = local_freeze_inputs(tmp_path, monkeypatch)
    manifest = inputs["manifest"]
    manifest["assets"][0]["duration_us"] -= 1_000_000
    last = manifest["segments"][-1]
    last["source_range_us"]["end"] -= 1_000_000
    with pytest.raises(ValueError, match="exceptions"):
        validate_protocol(protocol, manifest)
    protocol["terminal_window_exceptions"] = [{"segment_id": last["segment_id"],
        **last["source_range_us"], "reason": "source_terminal_window"}]
    validate_protocol(protocol, manifest)


@pytest.mark.parametrize("failure", ["first_repeat", "all_repeats", "warmup", "exception", "initialization"])
def test_every_failed_trial_is_retained(tmp_path, monkeypatch, failure):
    manifest, _ = _production_visual_docs()
    query = validate_dataset(_dataset(manifest), manifest)[0]
    segment = manifest["segments"][0]
    candidate = {"segment_id": segment["segment_id"], "asset_id": segment["asset_id"],
                 "source_range_us": segment["source_range_us"], "ranking_score": 0.9, "visual_score": 0.9}

    class ScriptedRetriever:
        def __init__(self, config):
            self.calls = 0
            self._visual_evidence = {}

        def _encoder_lazy(self):
            if failure == "initialization":
                raise RuntimeError("model unavailable")
            return OrderedFrameEncoder()

        def retrieve(self, *args, **kwargs):
            self.calls += 1
            if failure == "exception" and self.calls == 2:
                raise RuntimeError("trial exploded")
            failed = ((failure == "warmup" and self.calls == 1)
                      or (failure == "all_repeats" and self.calls > 1)
                      or (failure == "first_repeat" and self.calls == 2))
            status = "error" if failed else "ok"
            return {"status": status, "results": [{"query_id": query["query_id"], "status": status,
                    "errors": [], "candidates": [copy.deepcopy(candidate)]}]}

    monkeypatch.setattr("quickcut.retrieval_eval.Retriever", ScriptedRetriever)
    report = _evaluate_arm(manifest, [query], tmp_path, "test", 5, "max", 2)
    assert report["scheduled_trials"] == len(report["trials"]) == 2
    assert report["summary"] is None
    assert report["by_category"] == {"scene": None, "action": None}
    assert query["query_id"] in report["queries"]
    assert [row["repeat"] for row in report["trials"]] == [0, 1]
    for row in report["trials"]:
        assert row["arm"] == "multi_frame"
        if row["status"] != "ok":
            assert row["errors"]
    if failure in {"warmup", "initialization"}:
        assert all(row["status"] == "blocked" and row["latency_ms"] is None for row in report["trials"])
    elif failure == "first_repeat":
        assert [row["status"] for row in report["trials"]] == ["error", "ok"]
        assert report["trials"][0]["raw_candidates"][0]["ranking_score"] == 0.9


def test_runtime_scored_pool_must_match_frozen_ids(tmp_path, monkeypatch):
    manifest, _ = _production_visual_docs()
    query = validate_dataset(_dataset(manifest), manifest)[0]
    encoder = OrderedFrameEncoder()
    identity = {"synthetic": True}
    monkeypatch.setattr("quickcut.experiment_ground_truth.encoder_identity", lambda *a: identity)

    class MissingPoolRetriever:
        def __init__(self, config):
            self._visual_evidence = {"only-one": [{"score": 1}]}

        def _encoder_lazy(self):
            return encoder

        def retrieve(self, *args, **kwargs):
            return {"status": "empty", "results": [{"query_id": query["query_id"], "status": "empty", "candidates": []}],
                    "retrieval_profile": {"encoder": encoder.profile()}}

    monkeypatch.setattr("quickcut.retrieval_eval.Retriever", MissingPoolRetriever)
    bundle = {"dataset": {"candidate_segment_ids": [f"s{i}" for i in range(114)]},
              "protocol": {}, "encoder_identity": identity}
    report = _evaluate_arm(manifest, [query], tmp_path, "openclip", 5, "max", 2,
                           formal_bundle=bundle, actual_encoder=encoder)
    assert report["summary"] is None and len(report["trials"]) == 2
    assert "candidate pool" in report["warmups"][0]["errors"][0]["message"]
