"""Paired single-frame vs. multi-frame retrieval evaluation."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import platform
import statistics
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .retrieval import RetrievalConfig, Retriever
from .temporal_metrics import summarize_temporal, temporal_metrics, validate_intervals


DATASET_VERSION = "1.0"


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def validate_dataset(dataset: dict[str, Any], manifest: dict[str, Any]) -> list[dict[str, Any]]:
    if dataset.get("schema_version") != DATASET_VERSION or dataset.get("kind") != "QuickCutRetrievalEvaluation":
        raise ValueError("Expected QuickCutRetrievalEvaluation schema_version 1.0")
    annotation_status = dataset.get("annotation_status")
    if annotation_status != "human_verified":
        raise ValueError("Evaluation requires human-verified, adjudicated labels; current annotation_status is "
                         f"{annotation_status!r}")
    queries = dataset.get("queries")
    if not isinstance(queries, list) or not queries:
        raise ValueError("Evaluation dataset must include at least one query")
    segments = {segment["segment_id"]: segment for segment in manifest.get("segments", [])}
    assets = {asset["asset_id"]: asset for asset in manifest.get("assets", [])}
    seen_ids: set[str] = set()
    clean: list[dict[str, Any]] = []
    for index, raw in enumerate(queries):
        if not isinstance(raw, dict):
            raise ValueError(f"queries[{index}] must be an object")
        query = copy.deepcopy(raw)
        query_id = query.get("query_id")
        text = query.get("semantic_text")
        category = query.get("category")
        split = query.get("split", "test")
        positives = query.get("relevant_segment_ids")
        source_video_ids = query.get("source_video_ids")
        if not isinstance(query_id, str) or not query_id.strip() or query_id in seen_ids:
            raise ValueError(f"queries[{index}].query_id must be unique non-empty text")
        seen_ids.add(query_id)
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"{query_id}: semantic_text must be non-empty")
        if category not in {"scene", "action"}:
            raise ValueError(f"{query_id}: category must be scene or action")
        if split != "test":
            raise ValueError(f"{query_id}: this runner accepts test queries only; split by original video")
        unsupported = (dataset.get("ground_truth_policy") == "QC-MF-001-independent-human-v1"
                       and query.get("label_status") == "unsupported" and positives == [])
        if not isinstance(source_video_ids, list) or (not source_video_ids and not unsupported) or any(
                not isinstance(item, str) or not item.strip() for item in source_video_ids):
            raise ValueError(f"{query_id}: source_video_ids must list the relevant original videos")
        if not isinstance(positives, list) or (not positives and not unsupported) or any(
                not isinstance(item, str) for item in positives):
            raise ValueError(f"{query_id}: relevant_segment_ids must contain at least one segment ID")
        if len(positives) != len(set(positives)):
            raise ValueError(f"{query_id}: duplicate relevant segment IDs")
        unknown = sorted(set(positives) - segments.keys())
        if unknown:
            raise ValueError(f"{query_id}: unknown relevant segment IDs: {unknown}")
        positive_assets = {segments[item]["asset_id"] for item in positives}
        positive_asset_docs = [assets[item] for item in positive_assets]
        canonical_video_ids = {asset.get("content_hash") or asset["asset_id"] for asset in positive_asset_docs}
        supplied_video_ids = set(source_video_ids)
        accepted_video_ids = {identifier for asset in positive_asset_docs
                              for identifier in (asset["asset_id"], asset.get("content_hash")) if identifier}
        if not canonical_video_ids.issubset(supplied_video_ids) or not supplied_video_ids.issubset(accepted_video_ids):
            raise ValueError(f"{query_id}: source_video_ids must match the original videos with labeled positives")
        query["source_video_ids"] = sorted(canonical_video_ids)
        relevant_origins = {asset["origin"] for asset in positive_asset_docs}
        origins = query.get("allowed_origins", ["external", "user"])
        if not isinstance(origins, list) or not origins or any(origin not in {"user", "external"} for origin in origins):
            raise ValueError(f"{query_id}: allowed_origins must contain user and/or external")
        if not relevant_origins.issubset(set(origins)):
            raise ValueError(f"{query_id}: allowed_origins excludes the labeled relevant video")
        query["allowed_origins"] = origins
        query["top_k"] = 5
        if "temporal_ground_truth" in query:
            validate_intervals(query["temporal_ground_truth"], assets)
            if category != "action" and query["temporal_ground_truth"]:
                raise ValueError(f"{query_id}: temporal truth is only valid for action queries")
        clean.append(query)
    return clean


def _make_request(manifest: dict[str, Any], query: dict[str, Any], ordinal: int) -> dict[str, Any]:
    return {
        "schema_version": "0.1.0",
        "kind": "RetrievalRequest",
        "document_id": f"eval-{query['query_id']}",
        "project_id": manifest["project_id"],
        "revision": ordinal,
        "fixtures_only": False,
        "owner": "C",
        "inputs": [{"kind": "AssetManifest", "document_id": manifest["document_id"],
                     "revision": manifest["revision"]}],
        "queries": [{
            "query_id": query["query_id"],
            "beat_id": query["query_id"],
            "semantic_text": query["semantic_text"],
            "role": query.get("role", "primary_or_broll"),
            "allowed_origins": query["allowed_origins"],
            "duration_budget_us": query.get("duration_budget_us", 60_000_000),
            "top_k": 5,
            "iteration": 1,
            "beat_purpose": query.get("beat_purpose", "retrieval evaluation"),
        }],
        "iteration": 1,
        "max_iterations": 1,
        "iteration_notes": ["Held-out paired retrieval evaluation"],
        "status": "pending",
    }


def _summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    count = len(rows)
    top1 = sum(row["hit_at_1"] for row in rows)
    hit5 = sum(row["hit_at_5"] for row in rows)
    return {
        "queries": count,
        "top1_hits": top1,
        "top1_accuracy": top1 / count if count else 0.0,
        "hit_at_5_hits": hit5,
        "hit_at_5": hit5 / count if count else 0.0,
        "mean_latency_ms": statistics.fmean(row["latency_ms"] for row in rows) if rows else 0.0,
        "median_latency_ms": statistics.median(row["latency_ms"] for row in rows) if rows else 0.0,
        "temporal": summarize_temporal(rows),
    }


def _evaluate_arm(manifest: dict[str, Any], queries: list[dict[str, Any]], project_root: Path,
                  encoder: str, frame_count: int, aggregation: str, repeats: int,
                  *, formal_bundle: dict | None = None, actual_encoder=None) -> dict[str, Any]:
    retriever = Retriever(RetrievalConfig(encoder_mode=encoder, visual_frame_count=frame_count,
                                         visual_frame_aggregation=aggregation,
                                         transcript_weight=0.0, description_weight=0.0,
                                         predict_broll_tags=False))
    arm = "single_frame_baseline" if frame_count == 1 else "multi_frame"
    assets = {asset["asset_id"]: asset for asset in manifest["assets"]}
    segments = {segment["segment_id"]: segment for segment in manifest["segments"]}
    expected_ids = set(formal_bundle["dataset"]["candidate_segment_ids"]) if formal_bundle else None
    if actual_encoder is not None:
        retriever._encoder = actual_encoder
    trials, warmups, errors = [], [], []
    profile = {}
    initialization_error = None
    try:
        instance = retriever._encoder_lazy()
        profile = instance.profile()
        if formal_bundle:
            from .experiment_ground_truth import encoder_identity
            if encoder_identity(instance, formal_bundle["protocol"]) != formal_bundle["encoder_identity"]:
                raise ValueError("actual encoder identity differs from freeze")
    except Exception as exc:
        initialization_error = {"code": "ENCODER_INITIALIZATION_FAILED", "message": str(exc)}
        errors.append(initialization_error)

    def run(query, ordinal, repeat, phase, blocked=None):
        record = {"trial_id": f"{arm}:{phase}:{repeat}:{query['query_id']}",
                  "query_id": query["query_id"], "repeat": repeat, "arm": arm, "phase": phase,
                  "label_status": query.get("label_status", "supported"),
                  "temporal_ground_truth": query.get("temporal_ground_truth"),
                  "hit_at_1": None, "hit_at_5": None, "temporal": None,
                  "status": "blocked" if blocked else "error", "errors": [], "latency_ms": None,
                  "raw_candidates": [], "category": query["category"],
                  "candidate_status": None, "evaluated_candidate_ids": []}
        if blocked:
            record["errors"] = [copy.deepcopy(blocked)]
            return record
        started = time.perf_counter()
        try:
            retriever._visual_evidence.clear()
            result = retriever.retrieve(manifest, _make_request(manifest, query, ordinal), project_root=project_root,
                                        document_id=f"eval-{phase}-{frame_count}-{repeat}-{query['query_id']}")
            record["latency_ms"] = (time.perf_counter() - started) * 1000
            rows = result.get("results")
            if not isinstance(rows, list) or len(rows) != 1 or rows[0].get("query_id") != query["query_id"]:
                raise ValueError("retrieval result query mismatch")
            row = rows[0]
            candidates = copy.deepcopy(row.get("candidates", []))
            record.update(candidate_status=row.get("status"), raw_candidates=candidates,
                          errors=copy.deepcopy(result.get("errors", []) + row.get("errors", [])))
            # Retriever 为所有实际评分片段保存证据；Top5 不等于候选池。
            scored_ids = {sid for sid, frames in retriever._visual_evidence.items() if frames}
            record["evaluated_candidate_ids"] = sorted(scored_ids)
            if row.get("status") not in {"ok", "empty"} or result.get("status") not in {"ok", "empty"} or record["errors"]:
                if not record["errors"]:
                    record["errors"] = [{"code": "RETRIEVAL_FAILED", "message": row.get("reason", "error without diagnostics")}]
                return record
            if expected_ids is not None:
                if scored_ids != expected_ids or any(len(retriever._visual_evidence[sid]) != frame_count for sid in scored_ids):
                    raise ValueError("actual evaluated candidate pool/frame count differs from frozen 114 candidates")
                if result.get("retrieval_profile", {}).get("encoder") != profile:
                    raise ValueError("retrieval encoder profile drift")
            for candidate in candidates:
                segment = segments[candidate["segment_id"]]
                if candidate["asset_id"] != segment["asset_id"]:
                    raise ValueError("candidate asset does not match selected segment")
                if candidate.get("source_range_us") != segment.get("source_range_us"):
                    raise ValueError("candidate span does not match actual selected segment")
                if expected_ids is not None and candidate["segment_id"] not in expected_ids:
                    raise ValueError("returned candidate outside frozen pool")
                asset = assets[candidate["asset_id"]]
                candidate["source_identity"] = {
                    key: asset.get(key) for key in ("asset_id", "content_hash", "uri", "revision", "origin")}
            predicted = [candidate["segment_id"] for candidate in candidates]
            relevant = set(query["relevant_segment_ids"])
            record.update(status="ok", top_segment_ids=predicted,
                          top1_segment_id=predicted[0] if predicted else None,
                          hit_at_1=bool(predicted and predicted[0] in relevant),
                          hit_at_5=bool(relevant.intersection(predicted[:5])),
                          temporal=temporal_metrics(candidates, query.get("temporal_ground_truth")
                                                    if query["category"] == "action" else None))
        except Exception as exc:
            if record["latency_ms"] is None:
                record["latency_ms"] = (time.perf_counter() - started) * 1000
            record["errors"].append({"code": "TRIAL_FAILED", "message": str(exc)})
        return record

    warmup_started = time.perf_counter()
    for ordinal, query in enumerate(queries, start=1):
        warmups.append(run(query, ordinal, None, "warmup", initialization_error))
    feature_warmup_ms = (time.perf_counter() - warmup_started) * 1000
    warmup_failed = any(row["status"] != "ok" for row in warmups)
    blocked = {"code": "WARMUP_FAILED", "message": "timed trial not run because warmup failed"} if warmup_failed else None
    for repeat in range(repeats):
        for ordinal, query in enumerate(queries, start=1):
            trials.append(run(query, ordinal, repeat, "timed", blocked))
    for record in [*warmups, *trials]:
        errors.extend(record["errors"])
    predictions = {}
    for query in queries:
        selected = [row for row in trials if row["query_id"] == query["query_id"]]
        successful = all(row["status"] == "ok" for row in selected)
        values = [row["latency_ms"] for row in selected if row["latency_ms"] is not None]
        predictions[query["query_id"]] = {
            "category": query["category"], "status": "ok" if successful else "error",
            "source_video_ids": query["source_video_ids"], "relevant_segment_ids": query["relevant_segment_ids"],
            "temporal_ground_truth": query.get("temporal_ground_truth"), "trials": selected,
            "scheduled_repeats": repeats, "successful_repeats": sum(row["status"] == "ok" for row in selected),
            "latency_ms": statistics.fmean(values) if values else None,
            "latency_samples_ms": values,
            "hit_at_1": statistics.fmean(row["hit_at_1"] for row in selected) if successful else None,
            "hit_at_5": statistics.fmean(row["hit_at_5"] for row in selected) if successful else None,
        }
    def trial_counts(selected):
        return {"scheduled": len(selected),
                "evaluated": sum(row["status"] == "ok" for row in selected),
                "failed": sum(row["status"] == "error" for row in selected),
                "blocked": sum(row["status"] == "blocked" for row in selected),
                "unsupported": sum(row["label_status"] == "unsupported" for row in selected),
                "missing_ground_truth": sum(row["category"] == "action" and not row["temporal_ground_truth"]
                                            for row in selected)}

    valid = not errors and all(row["status"] == "ok" for row in trials)
    return {"frame_count": frame_count, "aggregation": aggregation, "encoder": profile,
            "trial_counts": trial_counts(trials),
            "trial_counts_by_category": {category: trial_counts([row for row in trials if row["category"] == category])
                                         for category in ("scene", "action")},
            "warmup_status": "error" if warmup_failed else "ok", "warmups": warmups,
            "feature_warmup_ms": feature_warmup_ms, "scheduled_trials": len(queries) * repeats,
            "successful_trials": sum(row["status"] == "ok" for row in trials), "trials": trials,
            "summary_unit": "query_repeat_trial", "summary": _summarize(trials) if valid else None,
            "by_category": {category: _summarize([row for row in trials if row["category"] == category])
                            if valid else None for category in ("scene", "action")},
            "queries": predictions, "errors": errors}


def evaluate(manifest: dict[str, Any], dataset: dict[str, Any], *, project_root: str | Path,
             encoder: str = "openclip", multi_frame_count: int = 5,
             aggregation: str = "max", repeats: int = 1, formal: bool = False) -> dict[str, Any]:
    bundle = dataset if formal else None
    actual_encoder = None
    if formal:
        from .experiment_ground_truth import validate_frozen, load_formal_encoder
        if encoder != "openclip":
            raise ValueError("formal evaluation only allows openclip; fallback/auto prohibited")
        if multi_frame_count != 5 or aggregation != "max":
            raise ValueError("QC-MF-001 formal evaluation requires five frames and max aggregation")
        dataset = validate_frozen(bundle, manifest, project_root)
        if repeats != bundle["protocol"]["repeats"]:
            raise ValueError("repeats differ from frozen protocol")
        actual_encoder, identity = load_formal_encoder(bundle["protocol"])
        if identity != bundle["encoder_identity"]:
            raise ValueError("actual encoder/tokenizer identity differs from freeze")
    elif dataset.get("ground_truth_policy") == "QC-MF-001-independent-human-v1":
        raise ValueError("strict dataset requires formal=True and its complete frozen evidence bundle")
    if manifest.get("fixtures_only") is not False:
        raise ValueError("Retrieval evaluation requires a production AssetManifest, not fixtures")
    if not 3 <= multi_frame_count <= 9:
        raise ValueError("multi_frame_count must be from 3 to 9")
    if type(repeats) is not int or not 1 <= repeats <= 20:
        raise ValueError("repeats must be an integer from 1 to 20")
    queries = validate_dataset(dataset, manifest)
    usable = [segment for segment in manifest.get("segments", []) if (segment.get("quality") or {}).get("usable")]
    short_segments = [segment["segment_id"] for segment in usable
                      if len(segment.get("keyframes") or []) < multi_frame_count]
    eligible_ids = {segment["segment_id"] for segment in usable if segment["segment_id"] not in short_segments}
    if not eligible_ids:
        raise ValueError(f"No usable segments have {multi_frame_count} frames; re-ingest with "
                         f"--keyframes-per-segment {multi_frame_count}")
    labeled_segments = {segment_id for query in queries for segment_id in query["relevant_segment_ids"]}
    excluded_positives = sorted(labeled_segments - eligible_ids)
    if excluded_positives:
        raise ValueError("Evaluation labels include short terminal segments excluded from the multi-frame arm: "
                         + ", ".join(excluded_positives[:5]))
    if formal and (eligible_ids != set(dataset["candidate_segment_ids"])
                   or len(eligible_ids) != 114
                   or any(query["allowed_origins"] != ["external", "user"] for query in queries)):
        raise ValueError("actual candidate pool differs from frozen 114 candidates")
    eval_manifest = copy.deepcopy(manifest)
    for segment in eval_manifest.get("segments", []):
        if segment.get("segment_id") not in eligible_ids:
            segment.setdefault("quality", {})["usable"] = False
    multi_available = len(eligible_ids)
    root = Path(project_root).expanduser().resolve()
    arm_options = {"formal_bundle": bundle, "actual_encoder": actual_encoder} if formal else {}
    baseline = _evaluate_arm(eval_manifest, queries, root, encoder, 1, aggregation, repeats, **arm_options)
    multi = _evaluate_arm(eval_manifest, queries, root, encoder, multi_frame_count, aggregation, repeats, **arm_options)
    if formal:
        validate_frozen(bundle, manifest, root)
    if baseline["errors"] or multi["errors"]:
        for arm_result in (baseline, multi):
            arm_result["summary"] = None
            arm_result["by_category"] = {"scene": None, "action": None}
    baseline_by_id = baseline["queries"]
    multi_by_id = multi["queries"]
    paired = [query for query in queries
              if baseline_by_id.get(query["query_id"], {}).get("status") == "ok"
              and multi_by_id.get(query["query_id"], {}).get("status") == "ok"]
    return {
        "schema_version": "1.0",
        "kind": "QuickCutRetrievalEvaluationResult",
        "dataset_id": dataset.get("dataset_id", "unnamed"),
        "dataset_fingerprint": hashlib.sha256(json.dumps(
            dataset, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")).hexdigest(),
        "manifest_fingerprint": hashlib.sha256(json.dumps(
            manifest, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")).hexdigest(),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "runtime": {"python": platform.python_version(), "platform": platform.platform(),
                    "retrieval_code_sha256": _file_sha256(Path(__file__).with_name("retrieval.py")),
                    "evaluator_code_sha256": _file_sha256(Path(__file__))},
        "manifest": {"document_id": manifest["document_id"], "revision": manifest["revision"],
                     "project_id": manifest["project_id"], "segment_count": len(manifest.get("segments", [])),
                     "usable_segment_count": len(usable), "multi_frame_segment_count": multi_available,
                     "excluded_short_segment_count": len(short_segments),
                     "excluded_short_segment_ids": short_segments},
        "evaluation": {"queries": len(queries), "paired_queries": len(paired), "repeats": repeats,
                       "annotation_validation": "strict_frozen" if formal else "legacy_not_strict",
                       "temporal_policy": "same asset; best interval IoU; Top5 max; missing/empty GT excluded as null",
                       "unsupported_query_policy": "included in retrieval denominator; no positive hit; temporal null",
                       "latency_scope": "hot_cache_query_only; model load and feature warmup excluded",
                       "warmup_excluded": True, "relevant_segment_policy": "any labeled relevant segment is a hit",
                       "split_unit": "original_video_id",
                       "frame_features_cached_during_timed_queries": True},
        "arms": {"single_frame_baseline": baseline, "multi_frame": multi},
        "paired_delta": (None if baseline["summary"] is None or multi["summary"] is None else {
            "top1_accuracy": multi["summary"]["top1_accuracy"] - baseline["summary"]["top1_accuracy"],
            "hit_at_5": multi["summary"]["hit_at_5"] - baseline["summary"]["hit_at_5"],
            "mean_latency_ms": multi["summary"]["mean_latency_ms"] - baseline["summary"]["mean_latency_ms"],
        }),
        "status": "error" if baseline["errors"] or multi["errors"] else "ok",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare QuickCut single-frame and multi-frame retrieval")
    parser.add_argument("--manifest", required=True, help="Production AssetManifest JSON")
    parser.add_argument("--queries", required=True, help="Human-labeled evaluation dataset JSON")
    parser.add_argument("--project-root", required=True, help="Directory that resolves manifest media URIs")
    parser.add_argument("--output", default="outputs/retrieval-evaluation.json")
    parser.add_argument("--encoder", choices=["openclip", "auto", "fallback"], default="openclip")
    parser.add_argument("--multi-frame-count", type=int, default=5)
    parser.add_argument("--aggregation", choices=["max", "mean"], default="max")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--legacy-nonformal", action="store_true",
                        help="显式使用旧验证入口；输出标记 legacy_not_strict，不能作为 QC-MF-001 正式结果")
    args = parser.parse_args(argv)
    output = Path(args.output)
    if output.is_symlink() or output.resolve() in {Path(args.manifest).resolve(), Path(args.queries).resolve()}:
        parser.error("--output must not overwrite an input or symbolic link")
    try:
        from .experiment_ground_truth import _read_json
        manifest = _read_json(args.manifest)
        dataset = _read_json(args.queries)
        report = evaluate(manifest, dataset, project_root=args.project_root, encoder=args.encoder,
                          multi_frame_count=args.multi_frame_count, aggregation=args.aggregation,
                          repeats=args.repeats, formal=not args.legacy_nonformal)
        output.parent.mkdir(parents=True, exist_ok=True)
        staged = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent,
                                             prefix=".retrieval-evaluation-", delete=False) as stream:
                staged = Path(stream.name)
                json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(staged, output)
        finally:
            if staged is not None:
                staged.unlink(missing_ok=True)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        print(json.dumps({"status": "failed", "message": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps({"status": report["status"], "dataset_id": report["dataset_id"],
                      "queries": report["evaluation"]["queries"],
                      "single_frame": report["arms"]["single_frame_baseline"]["summary"],
                      "multi_frame": report["arms"]["multi_frame"]["summary"],
                      "output": str(output)}, ensure_ascii=False))
    return 0 if report["status"] == "ok" else 2


if __name__ == "__main__":
    raise SystemExit(main())
