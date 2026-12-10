"""Build labeled contact sheets for human review of a QuickCut retrieval index."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path


def _font(size: int):
    from PIL import ImageFont
    for path in (
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/Library/Fonts/Arial.ttf",
    ):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            pass
    return ImageFont.load_default()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _source_catalog(path: str | Path | None) -> dict[str, dict]:
    if path is None:
        return {}
    source_path = Path(path).expanduser().resolve()
    records = json.loads(source_path.read_text(encoding="utf-8"))
    catalog = {}
    for item in records:
        media_path = (source_path.parent / item["path"]).resolve()
        if not media_path.is_file():
            raise ValueError(f"Source catalog file is missing: {media_path}")
        catalog["sha256:" + _sha256(media_path)] = {**item, "filename": media_path.name}
    return catalog


def build_contact_sheets(manifest: dict, project_root: str | Path, output_dir: str | Path, *,
                         sources: str | Path | None = None,
                         expected_frames: int = 5, rows_per_page: int = 12) -> dict:
    try:
        from PIL import Image, ImageDraw, ImageOps
    except ImportError as exc:
        raise RuntimeError("Contact sheets require QuickCut's image dependency: pip install -e '.[ingest]'") from exc
    if manifest.get("kind") != "AssetManifest" or manifest.get("fixtures_only") is not False:
        raise ValueError("Expected a production AssetManifest")
    if not 1 <= expected_frames <= 9 or not 1 <= rows_per_page <= 30:
        raise ValueError("expected_frames must be 1-9 and rows_per_page must be 1-30")
    root = Path(project_root).expanduser().resolve()
    source_by_hash = _source_catalog(sources)
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    assets = {asset["asset_id"]: asset for asset in manifest.get("assets", [])}
    segments = [segment for segment in manifest.get("segments", [])
                if (segment.get("quality") or {}).get("usable") and segment.get("keyframes")]
    segments.sort(key=lambda segment: (segment["asset_id"],
                                       segment["source_range_us"]["begin"], segment["segment_id"]))
    if not segments:
        raise ValueError("No usable keyframed segments found")
    excluded_short = [segment["segment_id"] for segment in segments
                      if len(segment.get("keyframes") or []) < expected_frames]
    segments = [segment for segment in segments if segment["segment_id"] not in excluded_short]
    if not segments:
        raise ValueError(f"No usable segments have {expected_frames} frames; re-index with "
                         f"--keyframes-per-segment {expected_frames}")

    thumbnail_width, thumbnail_height = 200, 112
    margin, row_gap, header_height = 18, 16, 34
    label_width = 282
    sheet_width = margin * 2 + label_width + expected_frames * thumbnail_width + (expected_frames - 1) * 8
    rows = []
    pages = 0
    body_font, small_font = _font(12), _font(10)
    for page_start in range(0, len(segments), rows_per_page):
        page_segments = segments[page_start:page_start + rows_per_page]
        page_no = pages + 1
        sheet_height = margin * 2 + header_height + len(page_segments) * (thumbnail_height + row_gap)
        sheet = Image.new("RGB", (sheet_width, sheet_height), "white")
        draw = ImageDraw.Draw(sheet)
        draw.text((margin, margin),
                  f"QuickCut retrieval annotation | page {page_no} | {len(page_segments)} windows",
                  fill="#172033", font=body_font)
        for row_no, segment in enumerate(page_segments, start=1):
            top = margin + header_height + (row_no - 1) * (thumbnail_height + row_gap)
            asset = assets[segment["asset_id"]]
            source = source_by_hash.get(asset.get("content_hash"), {})
            video = source.get("source_key") or source.get("filename") or Path(asset.get("uri", "")).name
            bounds = segment["source_range_us"]
            label = f"row {row_no:02d} | {video}"
            time_label = f"{bounds['begin'] / 1_000_000:.2f}s - {bounds['end'] / 1_000_000:.2f}s"
            draw.text((margin, top + 8), label[:38], fill="#172033", font=body_font)
            draw.text((margin, top + 30), time_label, fill="#485569", font=small_font)
            draw.text((margin, top + 50), segment["segment_id"][:37], fill="#485569", font=small_font)
            for frame_no, frame in enumerate(segment["keyframes"][:expected_frames]):
                uri = frame.get("uri", "")
                frame_path = (root / uri).resolve()
                if not frame_path.is_relative_to(root) or not frame_path.is_file():
                    raise ValueError(f"Missing or unsafe keyframe: {uri}")
                x = margin + label_width + frame_no * (thumbnail_width + 8)
                with Image.open(frame_path) as opened:
                    thumb = ImageOps.fit(opened.convert("RGB"), (thumbnail_width, thumbnail_height))
                sheet.paste(thumb, (x, top))
                draw.text((x + 4, top + thumbnail_height - 15),
                          f"{frame.get('source_time_us', 0) / 1_000_000:.2f}s",
                          fill="white", font=small_font, stroke_width=2, stroke_fill="#111827")
            rows.append({"page": page_no, "row": row_no,
                         "asset_id": segment["asset_id"], "source_uri": asset.get("uri", ""),
                         "source_key": source.get("source_key", ""),
                         "source_filename": source.get("filename", ""),
                         "content_hash": asset.get("content_hash", ""),
                         "segment_id": segment["segment_id"],
                         "start_seconds": bounds["begin"] / 1_000_000,
                         "end_seconds": bounds["end"] / 1_000_000,
                         "keyframe_source_times_seconds": json.dumps(
                             [frame.get("source_time_us", 0) / 1_000_000
                              for frame in segment["keyframes"][:expected_frames]])})
        filename = f"contact-sheet-{page_no:02d}.jpg"
        sheet.save(output / filename, quality=90, optimize=True)
        pages += 1
    with (output / "segment-index.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return {"status": "ok", "pages": pages, "segments": len(segments),
            "excluded_short_segments": excluded_short,
            "frames_per_segment": expected_frames, "output": str(output)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create contact sheets for human retrieval ground-truth labeling")
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--project-root", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--sources", help="Optional source catalog JSON, used to label source clips by their input names")
    parser.add_argument("--frames-per-segment", type=int, default=5)
    parser.add_argument("--rows-per-page", type=int, default=12)
    args = parser.parse_args(argv)
    try:
        manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
        result = build_contact_sheets(manifest, args.project_root, args.output_dir, sources=args.sources,
                                      expected_frames=args.frames_per_segment,
                                      rows_per_page=args.rows_per_page)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        print(json.dumps({"status": "failed", "message": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
