"""Typed request and response models matching the Plantain public HTTP API."""
from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

ImageTier = Literal["standard", "express"]
ImageAspectRatio = Literal["1:1", "16:9", "4:3", "3:4", "9:16"]
VideoDuration = Literal[4, 6, 8]
VideoAspectRatio = Literal["16:9", "9:16"]
VideoResolution = Literal["720p", "1080p"]
JobStatus = Literal["queued", "running", "succeeded", "failed"]


def _opt_float(value: Any) -> float | None:
    return float(value) if value is not None else None


def _opt_int(value: Any) -> int | None:
    return int(value) if value is not None else None


@dataclass(frozen=True, slots=True)
class ImageJob:
    """Status record returned by POST /v1/images and GET /v1/images/{id}."""

    id: str
    status: JobStatus
    aspect_ratio: str = "1:1"
    tier: str = "standard"
    created_at: float | None = None
    finished_at: float | None = None
    image_url: str | None = None
    error: str | None = None
    queue_position: int | None = None
    estimated_wait_s: float | None = None
    expected_wait: str | None = None
    credits_left: int | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ImageJob:
        return cls(
            id=str(data["id"]),
            status=data["status"],
            aspect_ratio=str(data.get("aspect_ratio") or "1:1"),
            tier=str(data.get("tier") or "standard"),
            created_at=_opt_float(data.get("created_at")),
            finished_at=_opt_float(data.get("finished_at")),
            image_url=data.get("image_url"),
            error=data.get("error"),
            queue_position=_opt_int(data.get("queue_position")),
            estimated_wait_s=_opt_float(data.get("estimated_wait_s")),
            expected_wait=data.get("expected_wait"),
            credits_left=_opt_int(data.get("credits_left")),
            raw=dict(data),
        )


@dataclass(frozen=True, slots=True)
class VideoJob:
    """Status record returned by POST /v1/videos and GET /v1/videos/{id}."""

    id: str
    status: JobStatus
    aspect_ratio: str = "16:9"
    media: str = "video"
    duration_s: int = 8
    resolution: str = "720p"
    credits: int = 8
    created_at: float | None = None
    finished_at: float | None = None
    video_url: str | None = None
    error: str | None = None
    queue_position: int | None = None
    estimated_wait_s: float | None = None
    expected_wait: str | None = None
    credits_left: int | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> VideoJob:
        return cls(
            id=str(data["id"]),
            status=data["status"],
            aspect_ratio=str(data.get("aspect_ratio") or "16:9"),
            media=str(data.get("media") or "video"),
            duration_s=int(data["duration_s"]) if data.get("duration_s") is not None else 8,
            resolution=str(data.get("resolution") or "720p"),
            credits=int(data["credits"]) if data.get("credits") is not None else 8,
            created_at=_opt_float(data.get("created_at")),
            finished_at=_opt_float(data.get("finished_at")),
            video_url=data.get("video_url"),
            error=data.get("error"),
            queue_position=_opt_int(data.get("queue_position")),
            estimated_wait_s=_opt_float(data.get("estimated_wait_s")),
            expected_wait=data.get("expected_wait"),
            credits_left=_opt_int(data.get("credits_left")),
            raw=dict(data),
        )


@dataclass(frozen=True, slots=True)
class GeneratedImage:
    """Completed image job and its downloaded PNG bytes."""

    job: ImageJob
    data: bytes = field(repr=False)
    content_type: str = "image/png"

    def save(self, path: str | os.PathLike[str]) -> Path:
        """Write the PNG bytes to disk, creating parent directories if needed."""
        target = Path(path)
        if target.parent:
            target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(self.data)
        return target


@dataclass(frozen=True, slots=True)
class GeneratedVideo:
    """Completed video job and its downloaded MP4 bytes."""

    job: VideoJob
    data: bytes = field(repr=False)
    content_type: str = "video/mp4"

    def save(self, path: str | os.PathLike[str]) -> Path:
        """Write the MP4 bytes to disk, creating parent directories if needed."""
        target = Path(path)
        if target.parent:
            target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(self.data)
        return target


@dataclass(frozen=True, slots=True)
class CreditPack:
    """Available credit pack entry from GET /v1/account."""

    credits: int
    price: dict[str, float]
    per_image: dict[str, float]

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CreditPack:
        return cls(
            credits=int(data["credits"]),
            price={str(k): float(v) for k, v in (data.get("price") or {}).items()},
            per_image={str(k): float(v) for k, v in (data.get("per_image") or {}).items()},
        )


@dataclass(frozen=True, slots=True)
class CreditChange:
    """Recent credit ledger entry from GET /v1/account."""

    created_at: float
    delta: int
    reason: str
    job_id: str | None = None
    amount_minor: int | None = None
    currency: str | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CreditChange:
        return cls(
            created_at=float(data["created_at"]),
            delta=int(data["delta"]),
            reason=str(data["reason"]),
            job_id=data.get("job_id"),
            amount_minor=_opt_int(data.get("amount_minor")),
            currency=data.get("currency"),
        )


@dataclass(frozen=True, slots=True)
class Account:
    """Account balance, pricing, and recent credit changes from GET /v1/account."""

    name: str
    credits: int
    credits_expire_at: float | None = None
    tiers: list[str] = field(default_factory=list)
    price_per_image: dict[str, float] = field(default_factory=dict)
    credits_per_video: int | None = None
    packs: list[CreditPack] = field(default_factory=list)
    recent_credit_changes: list[CreditChange] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Account:
        return cls(
            name=str(data["name"]),
            credits=int(data["credits"]),
            credits_expire_at=_opt_float(data.get("credits_expire_at")),
            tiers=[str(t) for t in (data.get("tiers") or [])],
            price_per_image={str(k): float(v) for k, v in (data.get("price_per_image") or {}).items()},
            credits_per_video=_opt_int(data.get("credits_per_video")),
            packs=[CreditPack.from_dict(p) for p in (data.get("packs") or [])],
            recent_credit_changes=[
                CreditChange.from_dict(c) for c in (data.get("recent_credit_changes") or [])
            ],
            raw=dict(data),
        )
