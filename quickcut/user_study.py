"""QuickCut 用户研究：任务内配对、用户间等权；缺失证据不补为观测。"""
from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


COUNT_FIELDS = ("displayed_shots", "retained_shots", "replaced_shots", "retrimmed_shots")
RATING_FIELDS = ("confidence_1_to_5", "relevance_1_to_5", "coherence_1_to_5")
NUMERIC_FIELDS = ("seconds_to_ready", *COUNT_FIELDS, *RATING_FIELDS, "adjustment_seconds")
METRICS = ("seconds_to_ready", "retention_rate", "adjustment_count", *RATING_FIELDS,
           "adjustment_seconds")
DELTA_KEYS = {key: ("confidence_delta" if key == "confidence_1_to_5" else key + "_delta")
              for key in METRICS}
SHOT_DEFINITION = (
    "retained_shots 指最终仍使用同一原始镜头身份的数量，重裁切仍算保留；"
    "retrimmed_shots 是 retained_shots 的子集。替换和保留互斥，"
    "retained_shots + replaced_shots <= displayed_shots，余量为删除/未使用；"
    "adjustment_count = replaced_shots + retrimmed_shots，统计受调整镜头数而非点击次数。"
)


def _text(row: dict, name: str) -> str:
    value = row.get(name)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{name} must be CSV text")
    return value.strip()


def _number(row: dict, name: str, index: int) -> int | float | None:
    raw = _text(row, name)
    if not raw:
        if name in RATING_FIELDS or name == "adjustment_seconds":
            return None
        raise ValueError(f"CSV row {index}: {name} is required")
    try:
        value = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError(f"CSV row {index}: {name} must be numeric") from exc
    if not value.is_finite() or value < 0 or not math.isfinite(float(value)):
        raise ValueError(f"CSV row {index}: {name} must be finite and non-negative")
    if name in COUNT_FIELDS or name in RATING_FIELDS:
        if value != value.to_integral_value():
            raise ValueError(f"CSV row {index}: {name} must be a whole number")
        if name in RATING_FIELDS and not 1 <= value <= 5:
            raise ValueError(f"CSV row {index}: {name} must be from 1 to 5")
        return int(value)
    return float(value)


def _mean(values: list) -> float | None:
    present = [value for value in values if value is not None]
    return statistics.fmean(present) if present else None


def _delta_summary(items: list[dict], key: str) -> dict:
    values = [row[key] for row in items if row[key] is not None]
    return {"mean": _mean(values), "median": statistics.median(values) if values else None,
            "n": len(values), "missing": len(items) - len(values)}


def _orders(items: list[str]) -> dict:
    counts = Counter(items)
    return {"XY": counts["XY"], "YX": counts["YX"], "paired_tasks": len(items),
            "approximately_balanced": (bool(counts["XY"] and counts["YX"])
                                       and abs(counts["XY"] - counts["YX"]) <= 1)}


def analyze(rows: list[dict[str, str]], *, optimized_code: str) -> dict[str, Any]:
    if optimized_code not in {"X", "Y"}:
        raise ValueError("optimized_code must be X or Y")
    baseline_code = "Y" if optimized_code == "X" else "X"
    paired: dict[tuple[str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
    for index, row in enumerate(rows, start=2):
        if None in row:
            raise ValueError(f"CSV row {index}: unexpected extra columns")
        participant, task = _text(row, "participant_id"), _text(row, "task_id")
        code = _text(row, "blind_condition").upper()
        category = _text(row, "task_category").lower() or None
        if not participant or not task:
            raise ValueError(f"CSV row {index}: participant_id and task_id are required")
        if code not in {"X", "Y"}:
            raise ValueError(f"CSV row {index}: blind_condition must be X or Y")
        if category not in {None, "scene", "action"}:
            raise ValueError(f"CSV row {index}: task_category must be scene or action")
        order = _text(row, "presentation_order")
        if order not in {"1", "2"}:
            raise ValueError(f"CSV row {index}: presentation_order must be 1 or 2")
        if code in paired[(participant, task)]:
            raise ValueError(f"CSV row {index}: duplicate condition {code} for {participant}/{task}")
        notes, old_notes = _text(row, "notes"), _text(row, "decision_notes")
        if notes and old_notes and notes != old_notes:
            raise ValueError(f"CSV row {index}: notes and decision_notes conflict")
        verified = _text(row, "editing_experience_verified").lower()
        if verified not in {"", "true", "false"}:
            raise ValueError(f"CSV row {index}: editing_experience_verified must be true/false or blank")
        origin = _text(row, "data_origin") or None
        if origin not in {None, "real_session", "synthetic"}:
            raise ValueError(f"CSV row {index}: data_origin must be real_session/synthetic or blank")
        values = {"participant_id": participant, "task_id": task, "blind_condition": code,
                  "task_category": category, "query_id": _text(row, "query_id") or None,
                  "presentation_order": order, "decision_notes": notes or old_notes or None,
                  "editing_experience": _text(row, "editing_experience") or None,
                  "editing_experience_verified": {"": None, "true": True, "false": False}[verified],
                  "experience_verification_evidence": _text(row, "experience_verification_evidence") or None,
                  "data_origin": origin}
        if verified == "true" and not (values["editing_experience"]
                                        and values["experience_verification_evidence"]):
            raise ValueError(f"CSV row {index}: verified experience requires description and evidence")
        for name in NUMERIC_FIELDS:
            values[name] = _number(row, name, index)
        if values["displayed_shots"] <= 0 or values["retained_shots"] > values["displayed_shots"]:
            raise ValueError(f"CSV row {index}: retained_shots must be <= displayed_shots, and displayed_shots > 0")
        if values["retained_shots"] + values["replaced_shots"] > values["displayed_shots"]:
            raise ValueError(f"CSV row {index}: retained and replaced shots must be mutually exclusive")
        if values["retrimmed_shots"] > values["retained_shots"]:
            raise ValueError(f"CSV row {index}: retrimmed_shots must be a subset of retained_shots")
        values["retention_rate"] = values["retained_shots"] / values["displayed_shots"]
        values["adjustment_count"] = values["replaced_shots"] + values["retrimmed_shots"]
        paired[(participant, task)][code] = values

    incomplete = [f"{p}/{t}" for (p, t), conditions in paired.items() if set(conditions) != {"X", "Y"}]
    if incomplete:
        raise ValueError("Each participant/task pair needs both blind conditions: " + ", ".join(incomplete[:5]))
    observations = []
    paired_deltas = []
    orders = []
    for (participant, task), conditions in sorted(paired.items()):
        x, y = conditions["X"], conditions["Y"]
        if {x["presentation_order"], y["presentation_order"]} != {"1", "2"}:
            raise ValueError(f"Each participant/task pair must have distinct X/Y order: {participant}/{task}")
        if x["task_category"] != y["task_category"]:
            raise ValueError(f"Task category must match between X/Y: {participant}/{task}")
        if x["query_id"] != y["query_id"]:
            raise ValueError(f"Query ID must match between X/Y: {participant}/{task}")
        observations.extend((x, y))
        sequence = "XY" if x["presentation_order"] == "1" else "YX"
        orders.append({"participant_id": participant, "task_id": task,
                       "task_category": x["task_category"], "sequence": sequence})
        optimized, baseline = conditions[optimized_code], conditions[baseline_code]
        delta = {"participant_id": participant, "task_id": task, "query_id": x["query_id"],
                 "task_category": x["task_category"], "presentation_sequence": sequence,
                 "baseline_decision_notes": baseline["decision_notes"],
                 "optimized_decision_notes": optimized["decision_notes"]}
        for metric, key in DELTA_KEYS.items():
            delta[key] = (optimized[metric] - baseline[metric]
                          if optimized[metric] is not None and baseline[metric] is not None else None)
        paired_deltas.append(delta)

    participants = sorted({p for p, _ in paired})
    participant_results = []
    experience = []
    for participant in participants:
        selected = [item for item in paired_deltas if item["participant_id"] == participant]
        result = {"participant_id": participant, "paired_tasks": len(selected),
                  "available_pairs": {metric: sum(item[key] is not None for item in selected)
                                      for metric, key in DELTA_KEYS.items()}}
        result.update({key: _mean([item[key] for item in selected]) for key in DELTA_KEYS.values()})
        participant_results.append(result)
        source = [item for item in observations if item["participant_id"] == participant]
        states = {item["editing_experience_verified"] for item in source
                  if item["editing_experience_verified"] is not None}
        if len(states) > 1:
            raise ValueError(f"Conflicting experience verification for {participant}")
        verified = next(iter(states)) if states else None
        experience.append({"participant_id": participant, "verified": verified,
                           "status": "verified" if verified is True else "not_verified" if verified is False else "unknown",
                           "descriptions": sorted({item["editing_experience"] for item in source
                                                   if item["editing_experience"]}),
                           "evidence": sorted({item["experience_verification_evidence"] for item in source
                                               if item["experience_verification_evidence"]})})

    def summarize(items: list[dict]) -> dict:
        people = sorted({item["participant_id"] for item in items})
        means = {}
        coverage = {}
        for metric in METRICS:
            person_means = [_mean([item[metric] for item in items if item["participant_id"] == p])
                            for p in people]
            means["retention_rate" if metric == "retention_rate" else "mean_" + metric] = _mean(person_means)
            coverage[metric] = {"participants": sum(v is not None for v in person_means),
                                "rows": sum(item[metric] is not None for item in items)}
        return {"sessions": len(items), "participants": len(people), "weighting": "equal_participant",
                **means, **{key: sum(item[key] for item in items) for key in COUNT_FIELDS},
                "count_totals_are_descriptive_only": True, "coverage": coverage}

    order_counts = _orders([item["sequence"] for item in orders])
    by_participant = {p: _orders([item["sequence"] for item in orders if item["participant_id"] == p])
                      for p in participants}
    by_task = {task: _orders([item["sequence"] for item in orders if item["task_id"] == task])
               for task in sorted({task for _, task in paired})}
    by_category = {category: _orders([item["sequence"] for item in orders
                                    if (item["task_category"] or "unknown") == category])
                   for category in sorted({item["task_category"] or "unknown" for item in orders})}
    warnings = []
    if orders and not order_counts["approximately_balanced"]:
        warnings.append("counterbalance: overall XY/YX counts are missing an order or differ by more than one")
    for name, groups in (("participant", by_participant), ("task", by_task), ("category", by_category)):
        for identifier, counts in groups.items():
            if not counts["approximately_balanced"]:
                warnings.append(f"counterbalance: {name} {identifier} lacks both orders or differs by more than one")
    missing = {key: sum(item[key] is None for item in observations)
               for key in (*RATING_FIELDS, "adjustment_seconds", "task_category", "query_id", "editing_experience")}
    if any(missing.values()):
        warnings.append("Missing fields remain null; confidence never substitutes for relevance or coherence")
    count_ok = 3 <= len(participants) <= 5
    verified_count = sum(item["verified"] is True for item in experience)
    if not count_ok:
        warnings.append("Actual participant count is outside the required 3-5 range")
    if verified_count != len(participants) or not participants:
        warnings.append("Editing experience is not verified for every participant")
    origin_counts = dict(Counter(item["data_origin"] or "unspecified" for item in observations))
    if observations and origin_counts.get("real_session", 0) != len(observations):
        warnings.append("Session provenance is synthetic or unspecified; do not present these records as verified real sessions")
    if not observations:
        warnings.append("No study observations; recruitment plans and templates are not sessions")
    return {
        "kind": "QuickCutUserStudySummary", "schema_version": "2.0",
        "status": "descriptive" if observations else "blocked",
        "blocked_reasons": [] if observations else ["no_study_rows"],
        "optimized_blind_code": optimized_code, "baseline_blind_code": baseline_code,
        "participants": len(participants), "paired_tasks": len(paired_deltas),
        "participant_requirement": {"required_min": 3, "required_max": 5, "actual": len(participants),
                                    "count_in_range": count_ok, "experience_verified_count": verified_count,
                                    "all_experience_verified": bool(participants) and verified_count == len(participants),
                                    "participants": experience},
        "data_origin_counts": origin_counts,
        "conditions": {code: summarize([item for item in observations if item["blind_condition"] == code])
                       for code in (baseline_code, optimized_code)},
        "by_task_category": {
            category: {code: summarize([item for item in observations
                                       if (item["task_category"] or "unknown") == category
                                       and item["blind_condition"] == code])
                       for code in (baseline_code, optimized_code)}
            for category in sorted({item["task_category"] or "unknown" for item in observations})},
        "primary_analysis_unit": "participant; mean paired task differences within participant, then equal participant weight",
        "paired_delta_optimized_minus_baseline": {
            metric: _delta_summary(participant_results, key) for metric, key in DELTA_KEYS.items()},
        "participant_paired_results": participant_results,
        "paired_results": paired_deltas,
        "observations": observations,
        "order_counts": {"overall": order_counts, "by_participant": by_participant,
                         "by_task": by_task, "by_task_category": by_category},
        "counterbalance_note": "Pair order {1,2} alone does not establish cross-pair counterbalance. Both sequences and count difference <=1 are checked; chronological alternation requires session logs.",
        "missing_field_counts": missing, "warnings": warnings,
        "shot_retention_definition": SHOT_DEFINITION,
        "interpretation_note": "Descriptive paired results only; small samples do not establish statistical significance. Provenance and experience fields are recorded declarations, not independent proof.",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Summarize paired QuickCut rough-cut user-study CSV")
    parser.add_argument("--input", required=True, help="CSV exported from the supplied session template")
    parser.add_argument("--optimized-code", choices=["X", "Y"], required=True,
                        help="Blind code assigned to the multi-frame version after data collection")
    parser.add_argument("--output", default="outputs/user-study-summary.json")
    args = parser.parse_args(argv)
    output, source = Path(args.output), Path(args.input)
    if output.is_symlink() or output.resolve() == source.resolve() or (output.exists() and source.exists() and output.samefile(source)):
        parser.error("--output must not overwrite the input or a symbolic link")
    try:
        with source.open(newline="", encoding="utf-8-sig") as stream:
            reader = csv.DictReader(stream)
            fields = reader.fieldnames or []
            if len(fields) != len(set(fields)):
                raise ValueError("CSV contains duplicate column names")
            required = {"participant_id", "task_id", "blind_condition", "presentation_order",
                        "seconds_to_ready", *COUNT_FIELDS}
            if not required.issubset(fields):
                raise ValueError("CSV missing required columns: " + ", ".join(sorted(required - set(fields))))
            report = analyze(list(reader), optimized_code=args.optimized_code)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    except (OSError, ValueError, csv.Error) as exc:
        print(json.dumps({"status": "failed", "message": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps({"status": report["status"], "participants": report["participants"],
                      "paired_tasks": report["paired_tasks"], "warnings": report["warnings"],
                      "output": str(output)}, ensure_ascii=False))
    return 2 if report["status"] == "blocked" else 0


if __name__ == "__main__":
    raise SystemExit(main())
