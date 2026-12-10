"""Small paired user-study summary for QuickCut rough-cut review sessions."""
from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any


NUMERIC_FIELDS = ("seconds_to_ready", "displayed_shots", "retained_shots", "replaced_shots",
                  "retrimmed_shots", "confidence_1_to_5")


def analyze(rows: list[dict[str, str]], *, optimized_code: str) -> dict[str, Any]:
    if optimized_code not in {"X", "Y"}:
        raise ValueError("optimized_code must be X or Y")
    paired: dict[tuple[str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
    for index, row in enumerate(rows, start=2):
        participant = (row.get("participant_id") or "").strip()
        task = (row.get("task_id") or "").strip()
        code = (row.get("blind_condition") or "").strip().upper()
        category = (row.get("task_category") or "").strip().lower()
        if not participant or not task:
            raise ValueError(f"CSV row {index}: participant_id and task_id are required")
        if code not in {"X", "Y"}:
            raise ValueError(f"CSV row {index}: blind_condition must be X or Y")
        if category not in {"scene", "action"}:
            raise ValueError(f"CSV row {index}: task_category must be scene or action")
        order = (row.get("presentation_order") or "").strip()
        if order not in {"1", "2"}:
            raise ValueError(f"CSV row {index}: presentation_order must be 1 or 2")
        if code in paired[(participant, task)]:
            raise ValueError(f"CSV row {index}: duplicate condition {code} for {participant}/{task}")
        values: dict[str, Any] = {"blind_condition": code, "task_category": category,
                                  "presentation_order": order,
                                  "decision_notes": (row.get("decision_notes") or "").strip()}
        for name in NUMERIC_FIELDS:
            raw = row.get(name, "").strip()
            if not raw:
                raise ValueError(f"CSV row {index}: {name} is required")
            try:
                value = float(raw)
            except ValueError as exc:
                raise ValueError(f"CSV row {index}: {name} must be numeric") from exc
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"CSV row {index}: {name} must be finite and non-negative")
            if name.endswith("shots") and not value.is_integer():
                raise ValueError(f"CSV row {index}: {name} must be a whole number")
            values[name] = int(value) if name.endswith("shots") else value
        if values["displayed_shots"] <= 0 or values["retained_shots"] > values["displayed_shots"]:
            raise ValueError(f"CSV row {index}: retained_shots must be <= displayed_shots, and displayed_shots > 0")
        if values["replaced_shots"] > values["displayed_shots"] or values["retrimmed_shots"] > values["displayed_shots"]:
            raise ValueError(f"CSV row {index}: adjustment counts cannot exceed displayed_shots")
        if not 1 <= values["confidence_1_to_5"] <= 5:
            raise ValueError(f"CSV row {index}: confidence_1_to_5 must be from 1 to 5")
        if not values["confidence_1_to_5"].is_integer():
            raise ValueError(f"CSV row {index}: confidence_1_to_5 must be a whole number")
        paired[(participant, task)][code] = values

    if not paired:
        raise ValueError("CSV contains no study rows")
    incomplete = [f"{participant}/{task}" for (participant, task), conditions in paired.items()
                  if set(conditions) != {"X", "Y"}]
    if incomplete:
        raise ValueError("Each participant/task pair needs both blind conditions: " + ", ".join(incomplete[:5]))
    unbalanced = [f"{participant}/{task}" for (participant, task), conditions in paired.items()
                  if {conditions["X"]["presentation_order"], conditions["Y"]["presentation_order"]} != {"1", "2"}]
    if unbalanced:
        raise ValueError("Each participant/task pair must counterbalance X/Y order: " + ", ".join(unbalanced[:5]))
    mismatched_categories = [f"{participant}/{task}" for (participant, task), conditions in paired.items()
                             if conditions["X"]["task_category"] != conditions["Y"]["task_category"]]
    if mismatched_categories:
        raise ValueError("Task category must match between X/Y: " + ", ".join(mismatched_categories[:5]))

    per_condition: dict[str, list[dict[str, Any]]] = {"X": [], "Y": []}
    paired_deltas = []
    for (participant, task), conditions in sorted(paired.items()):
        for code, values in conditions.items():
            per_condition[code].append(values)
        optimized = conditions[optimized_code]
        baseline = conditions["Y" if optimized_code == "X" else "X"]
        paired_deltas.append({
            "participant_id": participant,
            "task_id": task,
            "task_category": optimized["task_category"],
            "seconds_to_ready_delta": optimized["seconds_to_ready"] - baseline["seconds_to_ready"],
            "retention_rate_delta": (optimized["retained_shots"] / optimized["displayed_shots"]
                                     - baseline["retained_shots"] / baseline["displayed_shots"]),
            "adjustment_count_delta": (optimized["replaced_shots"] + optimized["retrimmed_shots"]
                                      - baseline["replaced_shots"] - baseline["retrimmed_shots"]),
            "confidence_delta": optimized["confidence_1_to_5"] - baseline["confidence_1_to_5"],
            "baseline_decision_notes": baseline["decision_notes"],
            "optimized_decision_notes": optimized["decision_notes"],
        })

    def summarize(items: list[dict[str, Any]]) -> dict[str, Any]:
        displayed = sum(item["displayed_shots"] for item in items)
        retained = sum(item["retained_shots"] for item in items)
        return {
            "sessions": len(items),
            "mean_seconds_to_ready": statistics.fmean(item["seconds_to_ready"] for item in items),
            "retained_shots": retained,
            "displayed_shots": displayed,
            "retention_rate": retained / displayed if displayed else 0.0,
            "replaced_shots": sum(item["replaced_shots"] for item in items),
            "retrimmed_shots": sum(item["retrimmed_shots"] for item in items),
            "mean_confidence_1_to_5": statistics.fmean(item["confidence_1_to_5"] for item in items),
        }

    def delta_summary(key: str) -> dict[str, float]:
        values = [row[key] for row in paired_deltas]
        return {"mean": statistics.fmean(values), "median": statistics.median(values)}

    baseline_code = "Y" if optimized_code == "X" else "X"
    return {
        "kind": "QuickCutUserStudySummary",
        "optimized_blind_code": optimized_code,
        "baseline_blind_code": baseline_code,
        "participants": len({participant for participant, _ in paired}),
        "paired_tasks": len(paired_deltas),
        "conditions": {code: summarize(per_condition[code]) for code in (baseline_code, optimized_code)},
        "by_task_category": {
            category: {code: summarize([item for item in per_condition[code]
                                        if item["task_category"] == category]) for code in (baseline_code, optimized_code)}
            for category in ("scene", "action")
            if any(item["task_category"] == category for values in per_condition.values() for item in values)
        },
        "paired_delta_optimized_minus_baseline": {
            "seconds_to_ready": delta_summary("seconds_to_ready_delta"),
            "retention_rate": delta_summary("retention_rate_delta"),
            "adjustment_count": delta_summary("adjustment_count_delta"),
            "confidence_1_to_5": delta_summary("confidence_delta"),
        },
        "paired_results": paired_deltas,
        "interpretation_note": "Descriptive paired results only; this small sample does not establish statistical significance.",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Summarize paired QuickCut rough-cut user-study CSV")
    parser.add_argument("--input", required=True, help="CSV exported from the supplied session template")
    parser.add_argument("--optimized-code", choices=["X", "Y"], required=True,
                        help="Blind code assigned to the multi-frame version after data collection")
    parser.add_argument("--output", default="outputs/user-study-summary.json")
    args = parser.parse_args(argv)
    output = Path(args.output)
    if output.is_symlink() or output.resolve() == Path(args.input).resolve():
        parser.error("--output must not overwrite the input or a symbolic link")
    try:
        with Path(args.input).open(newline="", encoding="utf-8-sig") as stream:
            report = analyze(list(csv.DictReader(stream)), optimized_code=args.optimized_code)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                          encoding="utf-8")
    except (OSError, ValueError, csv.Error) as exc:
        print(json.dumps({"status": "failed", "message": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps({"status": "ok", "paired_tasks": report["paired_tasks"],
                      "conditions": report["conditions"],
                      "paired_delta_optimized_minus_baseline": report["paired_delta_optimized_minus_baseline"],
                      "output": str(output)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
