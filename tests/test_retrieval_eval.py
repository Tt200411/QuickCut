from __future__ import annotations

import copy
import csv

import pytest

from quickcut.retrieval_eval import evaluate, validate_dataset
from quickcut.user_study import analyze
from quickcut.annotation import finalize_dataset
from quickcut.contact_sheets import build_contact_sheets
from test_retrieval import _production_visual_docs


class OrderedFrameEncoder:
    name = "ordered-frame-test"

    def profile(self):
        return {"encoder": self.name, "model": self.name}

    def encode_image(self, data):
        return [data[-1] / 255]

    def score_text_image(self, text, embedding):
        return embedding[0]


def _dataset(manifest):
    segment = manifest["segments"][0]
    asset = manifest["assets"][0]
    return {
        "schema_version": "1.0",
        "kind": "QuickCutRetrievalEvaluation",
        "dataset_id": "tiny-test",
        "annotation_status": "human_verified",
        "queries": [{
            "query_id": "action-01",
            "category": "action",
            "source_video_ids": [asset["content_hash"]],
            "semantic_text": "green action",
            "relevant_segment_ids": [segment["segment_id"]],
        }],
    }


def test_eval_runs_paired_arms_with_visual_only_scores(tmp_path, monkeypatch):
    monkeypatch.setattr("quickcut.retrieval.make_encoder", lambda mode: OrderedFrameEncoder())
    manifest, _ = _production_visual_docs()
    segment = manifest["segments"][0]
    segment["keyframes"] = []
    for index, value in enumerate((32, 96, 224), start=1):
        uri = f"frame-{index}.ppm"
        (tmp_path / uri).write_bytes(b"P6\n1 1\n255\n" + bytes([value, value, value]))
        segment["keyframes"].append({"uri": uri, "source_time_us": index * 100})
    report = evaluate(manifest, _dataset(manifest), project_root=tmp_path, encoder="test",
                      multi_frame_count=3, repeats=2)
    assert report["status"] == "ok"
    assert report["arms"]["single_frame_baseline"]["summary"]["top1_accuracy"] == 1
    assert report["arms"]["multi_frame"]["summary"]["hit_at_5"] == 1
    assert report["arms"]["single_frame_baseline"]["queries"]["action-01"]["latency_ms"] > 0
    assert report["arms"]["multi_frame"]["queries"]["action-01"]["latency_samples_ms"]


def test_eval_rejects_missing_frames_and_fixture_labels():
    manifest, _ = _production_visual_docs()
    dataset = _dataset(manifest)
    with pytest.raises(ValueError, match="have 3 frames"):
        evaluate(manifest, dataset, project_root=".", encoder="test", multi_frame_count=3)
    manifest["fixtures_only"] = True
    with pytest.raises(ValueError, match="not fixtures"):
        evaluate(manifest, dataset, project_root=".", encoder="test", multi_frame_count=3)


def test_eval_validates_query_source_and_positive_segments():
    manifest, _ = _production_visual_docs()
    dataset = _dataset(manifest)
    assert validate_dataset(dataset, manifest)[0]["query_id"] == "action-01"
    mismatch = copy.deepcopy(dataset)
    mismatch["queries"][0]["source_video_ids"] = ["another-video"]
    with pytest.raises(ValueError, match="must match"):
        validate_dataset(mismatch, manifest)
    mismatch = copy.deepcopy(dataset)
    mismatch["queries"][0]["relevant_segment_ids"] = []
    with pytest.raises(ValueError, match="at least one"):
        validate_dataset(mismatch, manifest)


def test_eval_rejects_unreviewed_annotation_labels():
    manifest, _ = _production_visual_docs()
    dataset = _dataset(manifest)
    dataset["annotation_status"] = "draft_unreviewed"
    with pytest.raises(ValueError, match="human-verified"):
        validate_dataset(dataset, manifest)


def test_user_study_summary_uses_paired_blind_conditions():
    base = {
        "participant_id": "p01", "task_id": "task01", "task_category": "action",
        "seconds_to_ready": "120", "displayed_shots": "5", "retained_shots": "3",
        "replaced_shots": "1", "retrimmed_shots": "1", "confidence_1_to_5": "3",
    }
    rows = [
        {**base, "blind_condition": "X", "presentation_order": "1", "seconds_to_ready": "90",
         "retained_shots": "4", "confidence_1_to_5": "4"},
        {**base, "blind_condition": "Y", "presentation_order": "2"},
    ]
    report = analyze(rows, optimized_code="X")
    assert report["paired_tasks"] == 1
    assert report["paired_delta_optimized_minus_baseline"]["seconds_to_ready"]["mean"] == -30
    assert report["paired_delta_optimized_minus_baseline"]["retention_rate"]["mean"] == pytest.approx(0.2)
    with pytest.raises(ValueError, match="both blind conditions"):
        analyze(rows[:1], optimized_code="X")


def test_annotation_finalizer_requires_two_annotators_and_adjudicates_disagreement():
    manifest, _ = _production_visual_docs()
    segment_id = manifest["segments"][0]["segment_id"]
    alternate = copy.deepcopy(manifest["segments"][0])
    alternate["segment_id"] = "alternate-valid-segment"
    alternate["source_range_us"] = {"begin": 5_000_000, "end": 10_000_000}
    manifest["segments"].append(alternate)
    rows = []
    for index in range(40):
        category = "scene" if index < 20 else "action"
        rows.append({"query_id": f"q-{index:02d}", "split": "test", "category": category,
                     "semantic_text": f"prompt {index}",
                     "annotator_1_segment_ids": segment_id,
                     "annotator_2_segment_ids": segment_id if index else "alternate-valid-segment",
                     "adjudicated_segment_ids": segment_id if index == 0 else ""})
    dataset = finalize_dataset(manifest, rows, dataset_id="labels-v1")
    assert dataset["annotation_status"] == "human_verified"
    assert dataset["queries"][0]["annotation"]["adjudicated"] is True
    assert dataset["queries"][1]["annotation"]["annotators_agreed"] is True
    rows[0]["adjudicated_segment_ids"] = ""
    with pytest.raises(ValueError, match="adjudicated_segment_ids"):
        finalize_dataset(manifest, rows, dataset_id="labels-v1")


def test_contact_sheets_map_source_names_and_exclude_short_windows(tmp_path):
    Image = pytest.importorskip("PIL.Image")
    import hashlib
    import json

    source_video = tmp_path / "walk.mp4"
    source_video.write_bytes(b"source bytes for contact sheet attribution")
    content_hash = "sha256:" + hashlib.sha256(source_video.read_bytes()).hexdigest()
    sources_json = tmp_path / "sources.json"
    sources_json.write_text(json.dumps([{"path": "walk.mp4", "source_key": "walk-demo"}]), encoding="utf-8")
    frames = []
    for index in range(5):
        uri = f"frame-{index}.png"
        Image.new("RGB", (32, 18), (index * 30, 90, 150)).save(tmp_path / uri)
        frames.append({"uri": uri, "source_time_us": index * 100_000})
    manifest = {
        "kind": "AssetManifest", "fixtures_only": False,
        "assets": [{"asset_id": "asset-1", "uri": "media/asset/r1.mp4", "content_hash": content_hash}],
        "segments": [
            {"segment_id": "eligible", "asset_id": "asset-1", "source_range_us": {"begin": 0, "end": 500_000},
             "quality": {"usable": True}, "keyframes": frames},
            {"segment_id": "short", "asset_id": "asset-1", "source_range_us": {"begin": 500_000, "end": 550_000},
             "quality": {"usable": True}, "keyframes": frames[:1]},
        ],
    }
    result = build_contact_sheets(manifest, tmp_path, tmp_path / "sheets", sources=sources_json)
    assert result["segments"] == 1 and result["excluded_short_segments"] == ["short"]
    assert (tmp_path / "sheets/contact-sheet-01.jpg").is_file()
    with (tmp_path / "sheets/segment-index.csv").open(encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    assert rows[0]["segment_id"] == "eligible"
    assert rows[0]["source_key"] == "walk-demo"


@pytest.mark.parametrize("failure", ["exception", "empty_diagnostics", "top_level", "warmup", "initialization"])
def test_failed_trials_keep_denominators_and_null_metrics(tmp_path, monkeypatch, failure):
    from quickcut.retrieval_eval import _evaluate_arm
    manifest, _ = _production_visual_docs()
    query = validate_dataset(_dataset(manifest), manifest)[0]

    class FailingRetriever:
        def __init__(self, config):
            self.calls = 0
            self._visual_evidence = {}

        def _encoder_lazy(self):
            if failure == "initialization":
                raise RuntimeError("测试模型加载失败")
            return OrderedFrameEncoder()

        def retrieve(self, *args, **kwargs):
            self.calls += 1
            fail = self.calls > 1 or failure == "warmup"
            if fail and failure == "exception":
                raise RuntimeError("测试检索失败")
            return {"status": "error" if fail and failure == "top_level" else "ok",
                    "results": [{"query_id": query["query_id"], "candidates": [],
                                 "status": "error" if fail and failure != "top_level" else "empty"}]}

    monkeypatch.setattr("quickcut.retrieval_eval.Retriever", FailingRetriever)
    result = _evaluate_arm(manifest, [query], tmp_path, "test", 5, "max", 2)
    assert result["summary"] is None
    assert result["by_category"] == {"scene": None, "action": None}
    assert len(result["warmups"]) == 1 and len(result["trials"]) == 2
    assert len({trial["trial_id"] for trial in result["trials"]}) == 2
    assert query["query_id"] in result["queries"]
    counts = result["trial_counts"]
    assert counts["scheduled"] == 2 and counts["evaluated"] == 0
    assert counts["failed"] + counts["blocked"] == 2
    for trial in result["trials"]:
        assert trial["errors"] and trial["raw_candidates"] == []
        assert trial["hit_at_1"] is None and trial["temporal"] is None
        assert trial["latency_ms"] is None if trial["status"] == "blocked" else trial["latency_ms"] >= 0
