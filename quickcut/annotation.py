"""Turn an adjudicated human CSV worksheet into the retrieval evaluator dataset."""
from __future__ import annotations

import argparse
import csv
import json
import os
import tempfile
from pathlib import Path


def _split_ids(value: str) -> list[str]:
    return sorted({item.strip() for item in value.replace("\n", ";").split(";") if item.strip()})


def finalize_dataset(manifest: dict, rows: list[dict[str, str]], *, dataset_id: str) -> dict:
    if manifest.get("kind") != "AssetManifest" or manifest.get("fixtures_only") is not False:
        raise ValueError("Human query annotation requires a production AssetManifest")
    if not rows:
        raise ValueError("Annotation worksheet is empty")
    segments = {segment["segment_id"]: segment for segment in manifest.get("segments", [])}
    assets = {asset["asset_id"]: asset for asset in manifest.get("assets", [])}
    queries = []
    query_ids: set[str] = set()
    for line, row in enumerate(rows, start=2):
        query_id = (row.get("query_id") or "").strip()
        text = (row.get("semantic_text") or "").strip()
        category = (row.get("category") or "").strip().lower()
        split = (row.get("split") or "test").strip()
        if not query_id or query_id in query_ids:
            raise ValueError(f"CSV line {line}: query_id must be unique and non-empty")
        query_ids.add(query_id)
        if not text or category not in {"scene", "action"}:
            raise ValueError(f"CSV line {line}: semantic_text and a scene/action category are required")
        if split != "test":
            raise ValueError(f"CSV line {line}: this finalizer builds the held-out test set only")
        annotator_a = _split_ids(row.get("annotator_1_segment_ids", ""))
        annotator_b = _split_ids(row.get("annotator_2_segment_ids", ""))
        adjudicated = _split_ids(row.get("adjudicated_segment_ids", ""))
        unknown_labels = (set(annotator_a) | set(annotator_b) | set(adjudicated)) - segments.keys()
        if unknown_labels:
            raise ValueError(f"CSV line {line}: unknown annotated segment IDs: {sorted(unknown_labels)}")
        if not annotator_a or not annotator_b:
            raise ValueError(f"CSV line {line}: both annotators must label all relevant segments")
        positives = annotator_a if annotator_a == annotator_b else adjudicated
        if not positives:
            raise ValueError(f"CSV line {line}: annotators disagree; adjudicated_segment_ids are required")
        if set(positives) - segments.keys():
            raise ValueError(f"CSV line {line}: unknown relevant segment IDs: "
                             f"{sorted(set(positives) - segments.keys())}")
        positive_assets = {segments[segment_id]["asset_id"] for segment_id in positives}
        video_ids = sorted({assets[asset_id].get("content_hash") or asset_id for asset_id in positive_assets})
        if not video_ids:
            raise ValueError(f"CSV line {line}: positive segments do not map to source videos")
        queries.append({
            "query_id": query_id,
            "split": "test",
            "category": category,
            "semantic_text": text,
            "source_video_ids": video_ids,
            "relevant_segment_ids": positives,
            "allowed_origins": sorted({assets[asset_id]["origin"] for asset_id in positive_assets}),
            "annotation": {
                "annotators_agreed": annotator_a == annotator_b,
                "adjudicated": bool(adjudicated) and annotator_a != annotator_b,
                "annotator_1_segment_ids": annotator_a,
                "annotator_2_segment_ids": annotator_b,
                "adjudicated_segment_ids": adjudicated,
                "notes": (row.get("annotation_notes") or "").strip(),
            },
        })
    expected = {"scene": 20, "action": 20}
    counts = {category: sum(query["category"] == category for query in queries)
              for category in ("scene", "action")}
    if counts != expected:
        raise ValueError(f"Expected a balanced 40-query test set ({expected}); got {counts}")
    return {
        "schema_version": "1.0",
        "kind": "QuickCutRetrievalEvaluation",
        "dataset_id": dataset_id,
        "annotation_status": "human_verified",
        "annotation_policy": {"annotators_per_query": 2, "disagreement_policy": "explicit adjudication",
                              "positive_segments": "all relevant segments, not only the first match"},
        "queries": queries,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Finalize the 40-query human-annotated retrieval test set")
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--annotations", required=True, help="Completed two-annotator CSV worksheet")
    parser.add_argument("--dataset-id", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    output = Path(args.output)
    if output.is_symlink() or output.resolve() in {Path(args.manifest).resolve(), Path(args.annotations).resolve()}:
        parser.error("--output must not overwrite an input or symbolic link")
    try:
        manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
        with Path(args.annotations).open(newline="", encoding="utf-8-sig") as stream:
            dataset = finalize_dataset(manifest, list(csv.DictReader(stream)), dataset_id=args.dataset_id)
        output.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent,
                                             prefix=".queries-", delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(dataset, stream, ensure_ascii=False, indent=2, allow_nan=False)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, output)
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)
    except (OSError, ValueError, TypeError, KeyError, csv.Error) as exc:
        print(json.dumps({"status": "failed", "message": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps({"status": "ok", "queries": len(dataset["queries"]), "output": str(output)},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
