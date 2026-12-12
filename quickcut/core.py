from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .asr import (
    assign_transcripts,
    load_transcript_sidecar,
    make_asr,
    save_transcript_sidecar,
)
from .encoder import make_encoder, ppm_to_png
from .types import IndexManifest, Shot, Timeline, TimelineItem


# Basic edits stay reviewable locally while leaving room for a complete
# hook→journey→close story. Keep these in one place so the CLI,
# API, Gradio UI, and timeline validator enforce the same contract.
MIN_TIMELINE_SECONDS = 5.0
MAX_TIMELINE_SECONDS = 60.0
DEFAULT_TIMELINE_SECONDS = 30.0
# Used when `search` / `localize` prompts do not name a duration.
DEFAULT_SEARCH_SECONDS = 15.0


def _run(command: list[str], *, input_bytes: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(command, input=input_bytes, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)


def _ffmpeg_binary() -> str:
    configured = os.getenv("QUICKCUT_FFMPEG")
    if configured and Path(configured).exists():
        return configured
    path = shutil.which("ffmpeg")
    if path:
        return path
    try:
        import imageio_ffmpeg  # type: ignore
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:
        raise RuntimeError("FFmpeg is required. Install it on PATH or run: pip install -e '.[runtime]'") from exc


def _require_binary(name: str) -> str:
    if name == "ffmpeg":
        return _ffmpeg_binary()
    path = shutil.which(name)
    if path:
        return path
    raise RuntimeError(f"{name} is required. Install FFmpeg and ensure it is on PATH.")


def probe_video(video_path: str | Path) -> dict[str, Any]:
    video_path = Path(video_path).expanduser()
    probe = shutil.which("ffprobe")
    if probe:
        result = _run([
            probe, "-v", "error", "-show_entries", "format=duration,size", "-of", "json", str(video_path)
        ])
        data = json.loads(result.stdout.decode("utf-8"))
        fmt = data.get("format", {})
        return {"duration": float(fmt.get("duration", 0.0)), "size": int(fmt.get("size", 0) or 0)}
    # imageio-ffmpeg bundles ffmpeg but not ffprobe. Parse its stable stderr
    # duration line so the demo still works on a clean macOS environment.
    result = subprocess.run([_ffmpeg_binary(), "-hide_banner", "-i", str(video_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    stderr = result.stderr.decode("utf-8", errors="replace")
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", stderr)
    if not match:
        raise RuntimeError("Could not read video duration; install ffprobe or provide a valid media file")
    hours, minutes, seconds = match.groups()
    duration = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    return {"duration": duration, "size": video_path.stat().st_size}


def extract_keyframe(video_path: str | Path, timestamp: float) -> bytes:
    ffmpeg = _require_binary("ffmpeg")
    result = _run([
        ffmpeg, "-hide_banner", "-loglevel", "error", "-ss", f"{timestamp:.3f}", "-i", str(video_path),
        "-frames:v", "1", "-vf", "scale=256:-2", "-f", "image2pipe", "-vcodec", "ppm", "pipe:1"
    ])
    return result.stdout


def _index_id(
    video_path: Path,
    source_size: int,
    source_mtime: float,
    window: float,
    stride: float,
    encoder: str,
    transcript_backend: str = "none",
    visual_frame_count: int = 1,
    visual_frame_aggregation: str = "max",
    encoder_profile: dict[str, Any] | None = None,
) -> str:
    key = f"{video_path.resolve()}|{source_size}|{source_mtime:.6f}|{window}|{stride}|{encoder}|{transcript_backend}"
    key += json.dumps({"frame_count": visual_frame_count, "aggregation": visual_frame_aggregation,
                       "strategy": "bin_midpoints_v1", "encoder_profile": encoder_profile or {}}, sort_keys=True)
    return hashlib.sha1(key.encode()).hexdigest()[:16]


def _cache_path(cache_dir: Path, index_id: str) -> Path:
    return cache_dir / f"{index_id}.json"


def save_manifest(manifest: IndexManifest, cache_dir: str | Path) -> Path:
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = _cache_path(cache_dir, manifest.index_id)
    path.write_text(json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load_manifest(path: str | Path) -> IndexManifest:
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    shots = [Shot(**shot) for shot in data.pop("shots", [])]
    manifest = IndexManifest(shots=shots, **data)
    # Older manifests did not persist shot transcripts.  If a sidecar exists,
    # hydrate those fields at load time while keeping the manifest JSON stable.
    if manifest.transcript_file:
        sidecar = path.parent / manifest.transcript_file
    else:
        sidecar = path.with_name(f"{manifest.index_id}.transcript.json")
    if sidecar.exists() and any(not shot.transcript for shot in manifest.shots):
        try:
            _payload, segments = load_transcript_sidecar(sidecar)
            assign_transcripts(manifest.shots, segments)
        except (OSError, ValueError, TypeError):
            # A damaged optional sidecar should not make a visual-only index
            # unusable.  Retrieval simply runs without transcript evidence.
            pass
    return manifest


def find_manifest(cache_dir: str | Path, index_id: str) -> IndexManifest:
    return load_manifest(_cache_path(Path(cache_dir), index_id))


def _encoder_profile(encoder) -> dict[str, Any]:
    profile = encoder.profile() if hasattr(encoder, "profile") else {"encoder": encoder.name}
    return {key: value for key, value in profile.items()
            if key not in {"requested_mode", "fallback_reason", "calibrated", "device"}}


def _validate_sampling(frame_count: int, aggregation: str) -> None:
    if type(frame_count) is not int or frame_count not in (1, 5):
        raise ValueError("visual_frame_count must be 1 or 5")
    if aggregation != "max":
        raise ValueError("visual_frame_aggregation must be max")


def _manifest_has_keyframes(manifest: IndexManifest) -> bool:
    """Only reuse visual indexes backed by the PNGs we actually extracted.

    Early caches stored embeddings alone, and the fallback encoder used to
    silently create entries even when FFmpeg failed to extract a frame. Neither
    is usable evidence for a visual language model.
    """
    if not manifest.shots:
        return False
    for shot in manifest.shots:
        if not shot.keyframe:
            return False
        if any(len(values) != manifest.visual_frame_count for values in
               (shot.frame_timestamps, shot.frame_keyframes, shot.frame_embeddings)):
            return False
        if any(not vector for vector in shot.frame_embeddings):
            return False
        for path in {shot.keyframe, *shot.frame_keyframes}:
            try:
                with Path(path).open("rb") as frame:
                    if frame.read(8) != b"\x89PNG\r\n\x1a\n":
                        return False
                    frame.seek(-12, 2)
                    if frame.read() != b"\x00\x00\x00\x00IEND\xaeB`\x82":
                        return False
            except (OSError, ValueError):
                return False
    return True


def build_index(
    video_path: str | Path,
    cache_dir: str | Path = "cache",
    *,
    window: float = 3.0,
    stride: float | None = None,
    encoder_mode: str | None = None,
    asr_mode: str | None = None,
    force: bool = False,
    visual_frame_count: int = 1,
    visual_frame_aggregation: str = "max",
) -> IndexManifest:
    _validate_sampling(visual_frame_count, visual_frame_aggregation)
    video_path = Path(video_path).expanduser().resolve()
    if not video_path.exists():
        raise FileNotFoundError(video_path)
    stride = window if stride is None else stride
    if not all(math.isfinite(value) and value > 0 for value in (window, stride)):
        raise ValueError("window and stride must be positive finite seconds")
    metadata = probe_video(video_path)
    encoder = make_encoder(encoder_mode)
    encoder_profile = _encoder_profile(encoder)
    asr = make_asr(asr_mode)
    index_id = _index_id(
        video_path, metadata["size"], video_path.stat().st_mtime, window, stride, encoder.name, asr.name,
        visual_frame_count, visual_frame_aggregation, encoder_profile,
    )
    existing = _cache_path(Path(cache_dir), index_id)
    if existing.exists() and not force:
        cached = load_manifest(existing)
        if _manifest_has_keyframes(cached):
            return cached
    duration = metadata["duration"]
    shots: list[Shot] = []
    # Store absolute keyframe paths in the manifest so a later API/UI process
    # can load cached images even when its working directory differs.
    keyframe_dir = Path(cache_dir).expanduser().resolve() / f"{index_id}.keyframes"
    keyframe_dir.mkdir(parents=True, exist_ok=True)
    start = 0.0
    while start < duration:
        end = min(duration, start + window)
        timestamps = [round(start + (end - start) * (i + 0.5) / visual_frame_count, 3)
                      for i in range(visual_frame_count)]
        embeddings, keyframes = [], []
        for frame_idx, timestamp in enumerate(timestamps):
            try:
                ppm = extract_keyframe(video_path, timestamp)
                embeddings.append(encoder.encode_image(ppm))
                suffix = "" if visual_frame_count == 1 else f"-frame-{frame_idx}"
                keyframe_path = keyframe_dir / f"shot-{len(shots):04d}{suffix}.png"
                keyframe_path.write_bytes(ppm_to_png(ppm))
                keyframes.append(str(keyframe_path))
            except Exception as exc:
                raise RuntimeError(f"Unable to encode keyframe at {timestamp:.2f}s: {exc}") from exc
        # 旧字段保留窗口中点，供 VLM 和 montage 使用；检索独立聚合逐帧分数。
        middle = visual_frame_count // 2
        shots.append(Shot(shot_id=f"shot-{len(shots):04d}", start=round(start, 3), end=round(end, 3),
                          keyframe=keyframes[middle], embedding=embeddings[middle], backend=encoder.name,
                          frame_timestamps=timestamps, frame_keyframes=keyframes, frame_embeddings=embeddings))
        start += stride
    transcript_segments = []
    if asr.name != "none":
        try:
            transcript_segments = asr.transcribe(video_path)
        except Exception as exc:
            # ``auto`` is intentionally resilient to a missing model download,
            # unsupported audio codec, or unavailable local runtime.  Explicit
            # backends surface the failure so callers know indexing is partial.
            requested_asr = (asr_mode or os.getenv("QUICKCUT_ASR", "none")).lower()
            if requested_asr == "auto":
                print(f"[quickcut] ASR unavailable, using visual-only index: {exc}")
                asr = make_asr("none")
                index_id = _index_id(
                    video_path, metadata["size"], video_path.stat().st_mtime, window, stride, encoder.name, asr.name,
                    visual_frame_count, visual_frame_aggregation, encoder_profile,
                )
            else:
                raise RuntimeError(f"Unable to transcribe source video with {asr.name}: {exc}") from exc
    assign_transcripts(shots, transcript_segments)
    transcript_file = None
    if transcript_segments or asr.name != "none":
        transcript_file = f"{index_id}.transcript.json"
        save_transcript_sidecar(
            Path(cache_dir) / transcript_file,
            transcript_segments,
            index_id=index_id,
            source_video=str(video_path),
            source_size=metadata["size"],
            source_mtime=video_path.stat().st_mtime,
            backend=asr.name,
            model=getattr(asr, "model", None),
            language=getattr(asr, "language", None),
        )
    manifest = IndexManifest(
        index_id=index_id, source_video=str(video_path), source_size=metadata["size"],
        source_mtime=video_path.stat().st_mtime, duration=duration, window=window, stride=stride,
        created_at=datetime.now(timezone.utc).isoformat(), encoder=encoder.name, shots=shots,
        transcript_backend=asr.name, transcript_file=transcript_file,
        visual_frame_count=visual_frame_count, visual_frame_aggregation=visual_frame_aggregation,
        encoder_profile=encoder_profile,
    )
    save_manifest(manifest, cache_dir)
    return manifest


def _tokens(text: str) -> set[str]:
    return {token.lower() for token in re.findall(r"[\w\u4e00-\u9fff]+", text, re.UNICODE) if len(token) > 1}


def _transcript_score(query: str, transcript: str) -> float:
    q, t = _tokens(query), _tokens(transcript)
    return len(q & t) / max(1, len(q))


_CREDIT_TERMS = ("credit", "credits", "end credit", "片尾", "谢幕", "片尾字幕", "结尾字幕")


def _query_allows_credits(query: str) -> bool:
    lowered = query.lower()
    return any(term in lowered for term in _CREDIT_TERMS)


def _probable_credit_shot(manifest: IndexManifest, shot: Shot, query: str) -> bool:
    """Conservatively identify end-credit windows for montage retrieval.

    Long-form sources often end with a text-heavy credit roll. Without OCR,
    the reliable signal available to the zero-weight MVP is that the roll is
    in the final part of the source. Keep short fixtures untouched and allow
    an explicit credits query to opt back in.
    """
    if manifest.duration < 60.0 or _query_allows_credits(query):
        return False
    tail_start = max(manifest.duration * 0.80, manifest.duration - 120.0)
    return shot.start >= tail_start


def parse_prompt(prompt: str, duration: float | None = None) -> tuple[list[str], float]:
    # The explicit lookahead handles both ASCII words and Chinese ``秒`` while
    # avoiding a partial match such as ``8 secondsLater``.
    duration_pattern = r"(?<!\d)(\d+(?:\.\d+)?)\s*(?:s|sec|secs|second|seconds|秒钟?)(?=$|[^A-Za-z])"
    matches = re.findall(duration_pattern, prompt.lower())
    budget = float(matches[0]) if matches else (duration or DEFAULT_SEARCH_SECONDS)
    budget = min(MAX_TIMELINE_SECONDS, max(MIN_TIMELINE_SECONDS, budget))
    clean = re.sub(duration_pattern, "", prompt, flags=re.I)
    beats = [piece.strip() for piece in re.split(r"[,;]|\band\b|\u548c|\u4e0e", clean, flags=re.I) if piece.strip()]
    return beats or [clean.strip() or prompt.strip()], budget


def localize(manifest: IndexManifest, prompt: str, *, encoder_mode: str | None = None, top_k: int = 3,
             threshold: float = 0.22, avoid_credits: bool = False) -> Timeline:
    beats, budget = parse_prompt(prompt)
    _validate_sampling(manifest.visual_frame_count, manifest.visual_frame_aggregation)
    encoder = make_encoder(encoder_mode or manifest.encoder)
    if manifest.encoder_profile and manifest.encoder_profile != _encoder_profile(encoder):
        raise ValueError("Index encoder profile differs from query encoder; rebuild the index")
    audit = {"frame_count": manifest.visual_frame_count, "aggregation": manifest.visual_frame_aggregation,
             "strategy": manifest.visual_sampling_strategy, "encoder_profile": manifest.encoder_profile,
             "shots": {shot.shot_id: {"timestamps": shot.frame_timestamps, "keyframes": shot.frame_keyframes}
                       for shot in manifest.shots}, "scores": []}
    beat_budget = budget / max(1, min(len(beats), top_k))
    ranked: list[tuple[float, Shot, str]] = []
    for beat in beats:
        candidates: list[tuple[float, Shot]] = []
        for shot in manifest.shots:
            if avoid_credits and _probable_credit_shot(manifest, shot, prompt):
                continue
            vectors = shot.frame_embeddings or ([shot.embedding] if shot.embedding else [])
            if manifest.visual_frame_count > 1 and len(vectors) != manifest.visual_frame_count:
                raise ValueError(f"Incomplete multi-frame embeddings for {shot.shot_id}")
            frame_scores = [encoder.score_text_image(beat, vector) for vector in vectors]
            visual_score = max(frame_scores) if frame_scores else 0.0
            transcript_score = 0.35 * _transcript_score(beat, shot.transcript)
            score = visual_score + transcript_score
            audit["scores"].append({"shot_id": shot.shot_id, "beat": beat, "frame_scores": frame_scores,
                                    "visual_score": visual_score, "transcript_score": transcript_score})
            candidates.append((score, shot))
        candidates.sort(key=lambda value: value[0], reverse=True)
        for score, shot in candidates[:top_k]:
            ranked.append((score, shot, beat))
    ranked.sort(key=lambda value: value[0], reverse=True)
    selected: list[tuple[float, Shot, str]] = []
    used: set[str] = set()
    target_capacity = budget
    candidate_limit = min(len(manifest.shots), max(top_k, math.ceil(budget / max(manifest.window, 0.1)) + 1))
    capacity = 0.0
    for score, shot, beat in ranked:
        if shot.shot_id in used:
            continue
        selected.append((score, shot, beat))
        used.add(shot.shot_id)
        capacity += min(shot.duration, beat_budget)
        if len(selected) >= candidate_limit or capacity >= target_capacity:
            break
    selected.sort(key=lambda value: value[1].start)
    if not selected or max(value[0] for value in selected) < threshold:
        return Timeline(version="1.0", source_video=manifest.source_video, query=prompt, duration_budget=budget,
                        index_id=manifest.index_id, coverage="abstain", visual_sampling=audit, message="No source segment cleared the confidence threshold; ask for a more concrete visual query or add licensed B-roll.")
    items: list[TimelineItem] = []
    remaining = budget
    for idx, (score, shot, beat) in enumerate(selected):
        length = min(shot.duration, beat_budget, remaining)
        if length <= 0.1:
            continue
        center = (shot.start + shot.end) / 2
        start = max(shot.start, center - length / 2)
        end = min(shot.end, start + length)
        items.append(TimelineItem(item_id=f"item-{idx:03d}", provenance="source", asset_id=shot.shot_id,
                                  start=round(start, 3), end=round(end, 3), score=round(score, 4), transcript=shot.transcript,
                                  license_note="Source video provided by user"))
        remaining -= end - start
    timeline = Timeline(version="1.0", source_video=manifest.source_video, query=prompt, duration_budget=budget,
                        index_id=manifest.index_id, coverage="source", items=items, visual_sampling=audit,
                        message=f"Retrieved {len(items)} source segment(s) with cached index {manifest.index_id}.")
    validate_timeline(timeline)
    return timeline


def validate_timeline(timeline: Timeline) -> None:
    if not MIN_TIMELINE_SECONDS <= timeline.duration_budget <= MAX_TIMELINE_SECONDS:
        raise ValueError(
            f"duration_budget must be between {MIN_TIMELINE_SECONDS:g} and "
            f"{MAX_TIMELINE_SECONDS:g} seconds"
        )
    if timeline.coverage == "source" and not timeline.items:
        raise ValueError("source timeline must contain at least one item")
    if timeline.coverage == "source" and timeline.duration < MIN_TIMELINE_SECONDS:
        raise ValueError(
            f"source timeline duration {timeline.duration:.2f}s is shorter than the "
            f"{MIN_TIMELINE_SECONDS:g}s minimum"
        )
    if timeline.duration > timeline.duration_budget + 0.05:
        raise ValueError(f"timeline duration {timeline.duration:.2f}s exceeds budget {timeline.duration_budget:.2f}s")
    for item in timeline.items:
        if item.end <= item.start:
            raise ValueError(f"invalid interval for {item.item_id}")
        if item.provenance not in {"source", "external", "generated"}:
            raise ValueError(f"invalid provenance for {item.item_id}")


def update_timeline(timeline: Timeline, edits: list[dict[str, Any]]) -> Timeline:
    """Apply replace/trim/reorder edits to a timeline without touching its index."""
    timeline = deepcopy(timeline)
    by_id = {item.item_id: item for item in timeline.items}
    for edit in edits:
        item_id = edit.get("item_id")
        if item_id not in by_id:
            raise KeyError(f"Unknown timeline item: {item_id}")
        item = by_id[item_id]
        if "start" in edit:
            item.start = float(edit["start"])
        if "end" in edit:
            item.end = float(edit["end"])
        if "asset_id" in edit:
            item.asset_id = str(edit["asset_id"])
        if "provenance" in edit:
            item.provenance = edit["provenance"]
        if "license_note" in edit:
            item.license_note = str(edit["license_note"])
    order = [str(edit["item_id"]) for edit in edits if "order" in edit]
    if order:
        timeline.items.sort(key=lambda item: order.index(item.item_id) if item.item_id in order else len(order))
    validate_timeline(timeline)
    return timeline


def _has_audio_stream(video_path: str | Path) -> bool:
    """Return whether a media file has an audio stream.

    ffprobe is optional in the MVP, so inspect bundled ffmpeg's stream listing
    when ffprobe is unavailable.  The command intentionally allows ffmpeg to
    exit non-zero because no output target is supplied.
    """
    result = subprocess.run(
        [_ffmpeg_binary(), "-hide_banner", "-i", str(video_path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    return bool(re.search(r"Stream #\S+[^\n]*Audio:", result.stderr.decode("utf-8", errors="replace")))


def render_timeline(timeline: Timeline, output_path: str | Path, *, preset: str | None = None) -> Path:
    validate_timeline(timeline)
    if timeline.coverage != "source" or not timeline.items:
        raise ValueError("Only source-backed timelines can be rendered by this MVP")
    output_path = Path(output_path).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = _require_binary("ffmpeg")
    source = Path(timeline.source_video)
    preset = preset or timeline.preset
    has_audio = _has_audio_stream(source)
    with tempfile.TemporaryDirectory(prefix="quickcut-render-") as temp:
        temp_dir = Path(temp)
        clips: list[Path] = []
        for idx, item in enumerate(timeline.items):
            # PCM intermediates avoid inserting AAC encoder priming/silence at
            # every cut. AAC is encoded once, after the complete join.
            clip = temp_dir / f"clip-{idx:03d}.mkv"
            filters = ["setpts=PTS-STARTPTS"]
            if preset == "warm":
                filters.append("eq=saturation=1.08:contrast=1.03")
            vf = ",".join(filters) if filters else "null"
            # Encode every segment with a stable stream layout before joining.  The
            # previous implementation explicitly dropped audio and then stream-copied
            # independently encoded clips into the final MP4.  That made every cut
            # silent and could leave players with broken H.264 reference frames.
            command = [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-ss", f"{item.start:.3f}",
                "-t", f"{item.duration:.3f}", "-i", str(source), "-map", "0:v:0",
                "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-bf", "0",
                "-pix_fmt", "yuv420p",
            ]
            if has_audio:
                # Reset each extracted audio segment as well.  AAC packet
                # timestamps otherwise retain a tiny encoder delay, which
                # accumulates at every concat boundary on some players.
                command += ["-map", "0:a:0", "-af",
                            "asetpts=PTS-STARTPTS,aresample=async=1:first_pts=0,"
                            f"apad,atrim=duration={item.duration:.6f}",
                            "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2"]
            else:
                command += ["-an"]
            command += [str(clip), "-y"]
            _run(command)
            clips.append(clip)
        concat = temp_dir / "concat.txt"
        # Matroska's duration may round to a video frame. Explicit durations
        # keep each cut at its requested audio/sample boundary.
        concat.write_text("\n".join(
            f"file '{clip.as_posix()}'\nduration {item.duration:.6f}"
            for clip, item in zip(clips, timeline.items)
        ), encoding="utf-8")
        join = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0",
            "-i", str(concat), "-map", "0:v:0", "-vf", "setpts=PTS-STARTPTS",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-bf", "0",
            "-pix_fmt", "yuv420p",
        ]
        if has_audio:
            join += ["-map", "0:a:0", "-af", "asetpts=PTS-STARTPTS,aresample=async=1:first_pts=0",
                     "-c:a", "aac", "-b:a", "192k",
                     "-ar", "48000", "-ac", "2"]
        else:
            join += ["-an"]
        # Keep the output bound to the timeline contract.  The concat demuxer
        # may add one AAC priming packet (typically < 20ms); truncating at the
        # requested duration prevents that packet from becoming an apparent
        # audio tail or a later A/V drift.
        join += ["-t", f"{timeline.duration:.3f}", "-movflags", "+faststart", str(output_path), "-y"]
        _run(join)
    return output_path
