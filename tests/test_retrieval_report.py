from __future__ import annotations

import json

import pytest

from quickcut.retrieval_report import build_report, generate_report


def _result():
    def row(category, video, baseline_hit, multi_hit, baseline_latency, multi_latency):
        base = {"category": category, "source_video_ids": [video],
                "relevant_segment_ids": [f"gold-{video}"], "top_segment_ids": [],
                "top1_segment_id": None, "hit_at_1": baseline_hit, "hit_at_5": baseline_hit,
                "candidate_status": "ok", "latency_ms": baseline_latency,
                "latency_samples_ms": [baseline_latency - 1, baseline_latency + 1]}
        multi = {**base, "hit_at_1": multi_hit, "hit_at_5": True,
                 "latency_ms": multi_latency,
                 "latency_samples_ms": [multi_latency - 1, multi_latency + 1]}
        return base, multi

    queries = [
        ("scene-a", *row("scene", "video-a", False, True, 10, 22)),
        ("scene-b", *row("scene", "video-a", True, True, 11, 21)),
        ("action-c", *row("action", "video-b", False, False, 9, 19)),
    ]
    baseline = {"frame_count": 1, "encoder": {"model": "test"},
                "queries": {qid: base for qid, base, _ in queries}}
    multi = {"frame_count": 5, "encoder": {"model": "test"},
             "queries": {qid: treatment for qid, _, treatment in queries}}
    return {"status": "ok", "dataset_id": "report-fixture", "manifest_fingerprint": "manifest-sha",
            "arms": {"single_frame_baseline": baseline, "multi_frame": multi}}


def test_build_report_pairs_queries_and_clusters_shared_source_video():
    report = build_report(_result(), replicates=200, seed=12)
    assert report["query_count"] == 3
    assert report["source_video_clusters"] == 2
    assert report["conditions"]["multi_frame"]["all"]["hit_at_5"] == 1
    assert report["paired_effect_multi_minus_single"]["all"]["top1_accuracy"]["mean"] == pytest.approx(1 / 3)
    assert report["paired_effect_multi_minus_single"]["all"]["mean_latency_ms"]["mean"] == pytest.approx(32 / 3)


def test_generate_report_writes_report_figures_and_csv(tmp_path):
    pytest.importorskip("matplotlib")
    user_study = {"participants": 2, "paired_tasks": 2,
                  "paired_results": [
                      {"participant_id": "p01", "seconds_to_ready_delta": -15, "retention_rate_delta": 0.2},
                      {"participant_id": "p02", "seconds_to_ready_delta": -8, "retention_rate_delta": 0.1},
                  ]}
    result = _result()
    report = generate_report(result, tmp_path / "run-report", user_study=user_study,
                             bootstrap_replicates=100, seed=10)
    output = tmp_path / "run-report"
    assert report["user_study"] == user_study
    assert json.loads((output / "report.json").read_text())["query_count"] == 3
    assert (output / "report.md").is_file()
    assert (output / "tables/per-query-results.csv").is_file()
    assert (output / "tables/metrics-by-arm-and-category.csv").is_file()
    assert (output / "figures/retrieval-metrics.png").stat().st_size > 1000
    assert (output / "figures/retrieval-metrics.svg").stat().st_size > 1000
    assert (output / "figures/retrieval-metrics.pdf").stat().st_size > 1000
    assert (output / "figures/query-latency.png").stat().st_size > 1000
    assert (output / "figures/query-latency.svg").stat().st_size > 1000
    assert (output / "figures/query-latency.pdf").stat().st_size > 1000
    assert (output / "figures/paired-query-outcomes.png").stat().st_size > 1000
    assert (output / "figures/user-study-paired-differences.png").stat().st_size > 1000
