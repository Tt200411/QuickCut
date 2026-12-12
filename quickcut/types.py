from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Literal


Provenance = Literal["source", "external", "generated"]


@dataclass
class Shot:
    shot_id: str
    start: float
    end: float
    keyframe: str | None = None
    transcript: str = ""
    embedding: list[float] = field(default_factory=list)
    backend: str = "fallback"
    frame_timestamps: list[float] = field(default_factory=list)
    frame_keyframes: list[str] = field(default_factory=list)
    frame_embeddings: list[list[float]] = field(default_factory=list)

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass
class TranscriptSegment:
    segment_id: str
    start: float
    end: float
    text: str

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass
class TimelineItem:
    item_id: str
    provenance: Provenance
    asset_id: str
    start: float
    end: float
    license_note: str = "Source video provided by user"
    score: float = 0.0
    transcript: str = ""

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass
class Timeline:
    version: str
    source_video: str
    query: str
    duration_budget: float
    index_id: str
    coverage: Literal["source", "abstain", "broll"]
    items: list[TimelineItem] = field(default_factory=list)
    message: str = ""
    preset: str = "clean"
    story: dict[str, Any] = field(default_factory=dict)
    narration: str = ""
    captions: list[dict[str, Any]] = field(default_factory=list)
    visual_sampling: dict[str, Any] = field(default_factory=dict)

    @property
    def duration(self) -> float:
        return sum(item.duration for item in self.items)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["duration"] = round(self.duration, 3)
        data["items"] = [asdict(item) for item in self.items]
        return data


@dataclass
class IndexManifest:
    index_id: str
    source_video: str
    source_size: int
    source_mtime: float
    duration: float
    window: float
    stride: float
    created_at: str
    encoder: str
    shots: list[Shot] = field(default_factory=list)
    transcript_backend: str = "none"
    transcript_file: str | None = None
    visual_frame_count: int = 1
    visual_frame_aggregation: str = "max"
    visual_sampling_strategy: str = "bin_midpoints_v1"
    encoder_profile: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["shots"] = [asdict(shot) for shot in self.shots]
        return data
