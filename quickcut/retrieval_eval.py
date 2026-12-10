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
        if not isinstance(source_video_ids, list) or not source_video_ids or any(
                not isinstance(item, str) or not item.strip() for item in source_video_ids):
            raise ValueError(f"{query_id}: source_video_ids must list the relevant original videos")
        if not isinstance(positives, list) or not positives or any(not isinstance(item, str) for item in positives):
            raise ValueError(f"{query_id}: relevant_segment_ids must contain at least one segment ID")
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
        origins = query.get("allowed_origins", sorted(relevant_origins))
        if not isinstance(origins, list) or not origins or any(origin not in {"user", "external"} for origin in origins):
            raise ValueError(f"{query_id}: allowed_origins must contain user and/or external")
        if not relevant_origins.issubset(set(origins)):
            raise ValueError(f"{query_id}: allowed_origins excludes the labeled relevant video")
        query["allowed_origins"] = origins
        query["top_k"] = 5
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
    }


def _evaluate_arm(manifest: dict[str, Any], queries: list[dict[str, Any]], project_root: Path,
                  encoder: str, frame_count: int, aggregation: str, repeats: int) -> dict[str, Any]:
    retriever = Retriever(RetrievalConfig(encoder_mode=encoder, visual_frame_count=frame_count,
                                           visual_frame_aggregation=aggregation,
                                           transcript_weight=0.0, description_weight=0.0,
                                           predict_broll_tags=False))
    retriever._encoder_lazy()
    warmup_started = time.perf_counter()
    warmups = [retriever.retrieve(
        manifest, _make_request(manifest, query, ordinal), project_root=project_root,
        document_id=f"eval-warmup-{frame_count}-{ordinal}",
    ) for ordinal, query in enumerate(queries, start=1)]
    feature_warmup_ms = (time.perf_counter() - warmup_started) * 1000
    timings: dict[str, list[float]] = {query["query_id"]: [] for query in queries}
    predictions: dict[str, dict[str, Any]] = {}
    errors: list[dict[str, Any]] = [error for warmup in warmups for error in warmup.get("errors", [])]
    if any(warmup.get("status") == "error" for warmup in warmups):
        return {"frame_count": frame_count, "aggregation": aggregation,
                "encoder": warmups[0].get("retrieval_profile", {}).get("encoder", {}),
                "warmup_status": "error", "feature_warmup_ms": feature_warmup_ms,
                "summary": None, "by_category": {"scene": None, "action": None},
                "queries": {}, "errors": errors}
    for repeat in range(repeats):
        for ordinal, query in enumerate(queries, start=1):
            request = _make_request(manifest, query, ordinal)
            started = time.perf_counter()
            result = retriever.retrieve(manifest, request, project_root=project_root,
                                        document_id=f"eval-{frame_count}-{repeat}-{query['query_id']}")
            elapsed = (time.perf_counter() - started) * 1000
            timings[query["query_id"]].append(elapsed)
            row = result["results"][0]
            if row.get("status") == "error":
                errors.extend(row.get("errors", []))
                continue
            candidates = row.get("candidates", [])
            predicted = [candidate["segment_id"] for candidate in candidates]
            relevant = set(query["relevant_segment_ids"])
            predictions[query["query_id"]] = {
                "category": query["category"],
                "source_video_ids": query["source_video_ids"],
                "relevant_segment_ids": query["relevant_segment_ids"],
                "top_segment_ids": predicted,
                "top1_segment_id": predicted[0] if predicted else None,
                "hit_at_1": bool(predicted and predicted[0] in relevant),
                "hit_at_5": bool(relevant.intersection(predicted[:5])),
                "latency_ms": elapsed,
                "candidate_status": row.get("status"),
            }
    rows = []
    for query in queries:
        row = predictions.get(query["query_id"])
        if row is None:
            continue
        values = timings[query["query_id"]]
        row["latency_ms"] = statistics.fmean(values) if values else 0.0
        row["latency_samples_ms"] = [round(value, 3) for value in values]
        rows.append(row)
    by_category = {
        category: _summarize([row for row in rows if row["category"] == category])
        for category in ("scene", "action")
    }
    return {
        "frame_count": frame_count,
        "aggregation": aggregation,
        "encoder": warmups[0].get("retrieval_profile", {}).get("encoder", {}),
        "warmup_status": "ok",
        "summary": _summarize(rows) if not errors else None,
        "by_category": by_category if not errors else {"scene": None, "action": None},
        "feature_warmup_ms": feature_warmup_ms,
        "queries": predictions,
        "errors": errors,
    }


def evaluate(manifest: dict[str, Any], dataset: dict[str, Any], *, project_root: str | Path,
             encoder: str = "openclip", multi_frame_count: int = 5,
             aggregation: str = "max", repeats: int = 1) -> dict[str, Any]:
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
    eval_manifest = copy.deepcopy(manifest)
    for segment in eval_manifest.get("segments", []):
        if segment.get("segment_id") not in eligible_ids:
            segment.setdefault("quality", {})["usable"] = False
    multi_available = len(eligible_ids)
    root = Path(project_root).expanduser().resolve()
    baseline = _evaluate_arm(eval_manifest, queries, root, encoder, 1, aggregation, repeats)
    multi = _evaluate_arm(eval_manifest, queries, root, encoder, multi_frame_count, aggregation, repeats)
    baseline_by_id = baseline["queries"]
    multi_by_id = multi["queries"]
    paired = [query for query in queries if query["query_id"] in baseline_by_id and query["query_id"] in multi_by_id]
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
    args = parser.parse_args(argv)
    output = Path(args.output)
    if output.is_symlink() or output.resolve() in {Path(args.manifest).resolve(), Path(args.queries).resolve()}:
        parser.error("--output must not overwrite an input or symbolic link")
    try:
        manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
        dataset = json.loads(Path(args.queries).read_text(encoding="utf-8"))
        report = evaluate(manifest, dataset, project_root=args.project_root, encoder=args.encoder,
                          multi_frame_count=args.multi_frame_count, aggregation=args.aggregation,
                          repeats=args.repeats)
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
