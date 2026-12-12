"""动作区间指标；时间单位为整数微秒，空真值不计作零分。"""
from __future__ import annotations

import statistics
from typing import Any


METRICS = ("top1_best_iou", "top5_best_iou", "r_at_1_tiou_0_5", "r_at_1_tiou_0_7")


def validate_intervals(intervals: Any, assets: dict[str, dict]) -> None:
    if not isinstance(intervals, list):
        raise ValueError("temporal_ground_truth must be a list")
    seen = set()
    for interval in intervals:
        if not isinstance(interval, dict) or interval.get("asset_id") not in assets:
            raise ValueError("temporal_ground_truth contains unknown asset ID")
        start, end = interval.get("start_us"), interval.get("end_us")
        duration = assets[interval["asset_id"]].get("duration_us")
        if (type(start) is not int or type(end) is not int or type(duration) is not int
                or not 0 <= start < end <= duration):
            raise ValueError("temporal_ground_truth interval is outside asset bounds or not integer microseconds")
        key = (interval["asset_id"], start, end)
        if key in seen:
            raise ValueError("duplicate temporal_ground_truth interval")
        seen.add(key)


def temporal_metrics(candidates: list[dict], ground_truth: list[dict] | None) -> dict:
    if not ground_truth:
        return {**dict.fromkeys(METRICS), "candidate_best_ious": None}
    scores = []
    for candidate in candidates[:5]:
        span = candidate.get("source_range_us") or {}
        start, end = span.get("begin"), span.get("end")
        if type(start) is not int or type(end) is not int or not 0 <= start < end:
            raise ValueError("predicted candidate must have its actual valid segment source_range_us")
        best = 0.0
        for truth in ground_truth:
            a, b = truth["start_us"], truth["end_us"]
            if type(a) is not int or type(b) is not int or not 0 <= a < b:
                raise ValueError("invalid temporal ground truth interval")
            if candidate["asset_id"] != truth["asset_id"]:
                continue
            intersection = max(0, min(end, b) - max(start, a))
            union = end - start + b - a - intersection
            best = max(best, intersection / union)
        scores.append(best)
    first = scores[0] if scores else 0.0
    return {"top1_best_iou": first, "top5_best_iou": max(scores, default=0.0),
            "r_at_1_tiou_0_5": float(first >= 0.5), "r_at_1_tiou_0_7": float(first >= 0.7),
            "candidate_best_ious": scores}


def summarize_temporal(rows: list[dict]) -> dict:
    action = [row for row in rows if row["category"] == "action"]
    valid = [row["temporal"] for row in action
             if row.get("temporal", {}).get("top1_best_iou") is not None]
    return {"action_queries": len(action), "evaluated_queries": len(valid),
            "missing_ground_truth_queries": len(action) - len(valid),
            **{key: statistics.fmean(row[key] for row in valid) if valid else None for key in METRICS}}
