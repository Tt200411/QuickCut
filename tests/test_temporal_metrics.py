import copy

import pytest

from quickcut.retrieval_eval import _evaluate_arm, validate_dataset
from quickcut.temporal_metrics import summarize_temporal, temporal_metrics, validate_intervals
from test_retrieval import _production_visual_docs
from test_retrieval_eval import _dataset


def candidate(asset="a", start=0, end=10):
    return {"asset_id": asset, "source_range_us": {"begin": start, "end": end}}


def test_same_asset_best_interval_top5_and_thresholds():
    truth = [{"asset_id": "a", "start_us": 0, "end_us": 5},
             {"asset_id": "a", "start_us": 20, "end_us": 30}]
    result = temporal_metrics([candidate(), candidate(start=20, end=30)], truth)
    assert result["top1_best_iou"] == 0.5
    assert result["top5_best_iou"] == 1
    assert result["r_at_1_tiou_0_5"] == 1 and result["r_at_1_tiou_0_7"] == 0
    assert temporal_metrics([candidate(end=7)], [{"asset_id": "a", "start_us": 0, "end_us": 10}])["r_at_1_tiou_0_7"] == 1
    assert temporal_metrics([candidate("wrong")], truth)["top1_best_iou"] == 0
    assert temporal_metrics([], truth)["top1_best_iou"] == 0
    assert temporal_metrics([candidate(start=10, end=20)], truth)["top1_best_iou"] == 0
    assert temporal_metrics([candidate("wrong")] * 5 + [candidate(end=5)], truth)["top5_best_iou"] == 0


def test_missing_and_empty_gt_null_and_macro_denominator():
    for truth in (None, []):
        assert temporal_metrics([candidate()], truth)["top1_best_iou"] is None
    rows = [{"category": "action", "temporal": temporal_metrics([candidate()], None)},
            {"category": "action", "temporal": temporal_metrics([candidate()], [{"asset_id": "a", "start_us": 0, "end_us": 5}])},
            {"category": "scene", "temporal": temporal_metrics([], None)}]
    summary = summarize_temporal(rows)
    assert summary["top1_best_iou"] == 0.5
    assert summary["evaluated_queries"] == summary["missing_ground_truth_queries"] == 1
    assert summarize_temporal([])["top1_best_iou"] is None


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1, True, 0.5])
def test_nonfinite_and_invalid_intervals_rejected(value):
    with pytest.raises(ValueError):
        validate_intervals([{"asset_id": "a", "start_us": value, "end_us": 10}], {"a": {"duration_us": 20}})
    with pytest.raises(ValueError):
        temporal_metrics([candidate(start=value)], [{"asset_id": "a", "start_us": 0, "end_us": 10}])


def test_optional_temporal_validation_preserves_old_fixture():
    manifest, _ = _production_visual_docs()
    dataset = _dataset(manifest)
    validate_dataset(dataset, manifest)
    dataset["queries"][0]["temporal_ground_truth"] = []
    validate_dataset(dataset, manifest)
    dataset["queries"][0]["temporal_ground_truth"] = [{"asset_id": "unknown", "start_us": 0, "end_us": 1}]
    with pytest.raises(ValueError, match="unknown asset"):
        validate_dataset(dataset, manifest)


def test_arm_uses_selected_segment_not_whole_asset(tmp_path, monkeypatch):
    manifest, _ = _production_visual_docs()
    segment, asset = manifest["segments"][0], manifest["assets"][0]
    segment["source_range_us"] = {"begin": 100, "end": 200}
    asset["duration_us"] = 10000
    query = validate_dataset(_dataset(manifest), manifest)[0]
    query["temporal_ground_truth"] = [{"asset_id": asset["asset_id"], "start_us": 100, "end_us": 150}]
    prediction = {"segment_id": segment["segment_id"], "asset_id": asset["asset_id"],
                  "source_range_us": copy.deepcopy(segment["source_range_us"]), "ranking_score": 0.88,
                  "visual_score": 0.88}

    class FakeRetriever:
        def __init__(self, config):
            self._visual_evidence = {}

        def _encoder_lazy(self):
            from test_retrieval_eval import OrderedFrameEncoder
            return OrderedFrameEncoder()

        def retrieve(self, *args, **kwargs):
            return {"status": "ok", "results": [{"query_id": query["query_id"],
                    "status": "ok", "candidates": [prediction]}]}

    monkeypatch.setattr("quickcut.retrieval_eval.Retriever", FakeRetriever)
    result = _evaluate_arm(manifest, [query], tmp_path, "test", 5, "max", 1)
    row = result["queries"][query["query_id"]]["trials"][0]
    assert row["temporal"]["top1_best_iou"] == 0.5
    assert row["raw_candidates"][0]["source_identity"]["content_hash"] == asset["content_hash"]
    assert row["raw_candidates"][0]["ranking_score"] == 0.88
    assert result["summary"]["temporal"]["top1_best_iou"] == 0.5
    prediction["source_range_us"] = {"begin": 0, "end": 10000}
    failed = _evaluate_arm(manifest, [query], tmp_path, "test", 5, "max", 1)
    assert failed["summary"] is None
    assert "actual selected segment" in failed["warmups"][0]["errors"][0]["message"]
    assert len(failed["trials"]) == 1 and failed["trials"][0]["status"] == "blocked"
