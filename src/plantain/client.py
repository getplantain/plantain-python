"""Sync and async HTTP clients for the Plantain API."""
from __future__ import annotations

import asyncio
import os
import time
from dataclasses import replace
from typing import Any, TypeVar
from urllib.parse import quote

import httpx

from ._version import __version__
from .errors import (
    AuthenticationError,
    JobFailedError,
    PlantainError,
    PlantainTimeoutError,
    build_http_error,
)
from .types import (
    Account,
    GeneratedImage,
    GeneratedVideo,
    ImageAspectRatio,
    ImageJob,
    ImageTier,
    VideoAspectRatio,
    VideoDuration,
    VideoJob,
    VideoResolution,
)

DEFAULT_BASE_URL = "https://getplantain.com"

_JobT = TypeVar("_JobT", ImageJob, VideoJob)


class _BaseClient:
    """Shared configuration, payload builders, and polling state helpers."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str | None = None,
        poll_interval: float = 2.0,
        image_timeout: float = 600.0,
        video_timeout: float = 900.0,
        request_timeout: float = 60.0,
    ) -> None:
        raw_key = api_key if api_key is not None else os.environ.get("PLANTAIN_API_KEY", "")
        key = raw_key.strip()
        if not key:
            raise AuthenticationError(
                "Missing PLANTAIN_API_KEY. Sign in at https://getplantain.com/signin "
                "to get an API key (includes 5 free credits)."
            )
        if poll_interval < 0:
            raise ValueError("poll_interval must be >= 0")
        if image_timeout <= 0 or video_timeout <= 0 or request_timeout <= 0:
            raise ValueError("timeouts must be > 0")

        raw_url = base_url if base_url is not None else os.environ.get("PLANTAIN_API_URL", DEFAULT_BASE_URL)
        resolved_url = (raw_url or DEFAULT_BASE_URL).strip().rstrip("/")
        if not resolved_url:
            resolved_url = DEFAULT_BASE_URL

        self._api_key = key
        self._base_url = resolved_url
        self._poll_interval = float(poll_interval)
        self._image_timeout = float(image_timeout)
        self._video_timeout = float(video_timeout)
        self._request_timeout = float(request_timeout)
        self._headers = {
            "Authorization": f"Bearer {self._api_key}",
            "User-Agent": f"getplantain-python/{__version__}",
        }

    @property
    def base_url(self) -> str:
        return self._base_url

    @staticmethod
    def _image_path(job_id: str) -> str:
        return f"/v1/images/{quote(job_id, safe='')}"

    @staticmethod
    def _video_path(job_id: str) -> str:
        return f"/v1/videos/{quote(job_id, safe='')}"

    @staticmethod
    def _image_payload(prompt: str, aspect_ratio: ImageAspectRatio, tier: ImageTier) -> dict[str, Any]:
        return {"prompt": prompt, "aspect_ratio": aspect_ratio, "tier": tier}

    @staticmethod
    def _video_payload(
        prompt: str,
        duration_s: VideoDuration,
        aspect_ratio: VideoAspectRatio,
        resolution: VideoResolution,
    ) -> dict[str, Any]:
        return {
            "prompt": prompt,
            "duration_s": duration_s,
            "aspect_ratio": aspect_ratio,
            "resolution": resolution,
        }

    @staticmethod
    def _decode_json(response: httpx.Response) -> dict[str, Any]:
        if response.is_error:
            raise build_http_error(response)
        try:
            data = response.json()
        except ValueError as exc:
            raise PlantainError(
                f"Invalid JSON response from Plantain API (status {response.status_code}).",
                status_code=response.status_code,
            ) from exc
        if not isinstance(data, dict):
            raise PlantainError(
                f"Unexpected JSON payload from Plantain API (status {response.status_code}).",
                status_code=response.status_code,
            )
        return data

    @staticmethod
    def _decode_bytes(response: httpx.Response) -> tuple[bytes, str]:
        if response.is_error:
            raise build_http_error(response)
        content_type = response.headers.get("content-type", "application/octet-stream")
        return response.content, content_type

    @staticmethod
    def _merge_submitted(submitted: _JobT, finished: _JobT) -> _JobT:
        if finished is submitted:
            return finished
        return replace(
            finished,
            credits_left=finished.credits_left if finished.credits_left is not None else submitted.credits_left,
            expected_wait=finished.expected_wait if finished.expected_wait is not None else submitted.expected_wait,
        )

    def _next_poll_delay(
        self,
        job: _JobT,
        status_path: str,
        deadline: float,
        interval: float,
    ) -> float | None:
        if job.status == "succeeded":
            return None
        if job.status == "failed":
            raise JobFailedError(
                f"Generation failed (credits were automatically refunded): {job.error or 'unknown error'}",
                job=job,
            )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PlantainTimeoutError(
                f"Timed out waiting for job {job.id} (last status: {job.status}). "
                f"It may still finish; check {self._base_url}{status_path}.",
                job=job,
            )
        return min(interval, remaining)

    def _resolve_poll_params(
        self,
        poll_interval: float | None,
        timeout: float | None,
        default_timeout: float,
    ) -> tuple[float, float]:
        interval = self._poll_interval if poll_interval is None else float(poll_interval)
        limit = default_timeout if timeout is None else float(timeout)
        if interval < 0:
            raise ValueError("poll_interval must be >= 0")
        if limit <= 0:
            raise ValueError("timeout must be > 0")
        return interval, time.monotonic() + limit


class Plantain(_BaseClient):
    """Synchronous client for the Plantain HTTP API."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str | None = None,
        poll_interval: float = 2.0,
        image_timeout: float = 600.0,
        video_timeout: float = 900.0,
        request_timeout: float = 60.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        super().__init__(
            api_key,
            base_url=base_url,
            poll_interval=poll_interval,
            image_timeout=image_timeout,
            video_timeout=video_timeout,
            request_timeout=request_timeout,
        )
        self._owns_client = http_client is None
        self._client = http_client if http_client is not None else httpx.Client(timeout=self._request_timeout)

    def __enter__(self) -> Plantain:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _request(self, method: str, path: str, *, json_body: dict[str, Any] | None = None) -> httpx.Response:
        try:
            return self._client.request(
                method,
                f"{self._base_url}{path}",
                headers=self._headers,
                json=json_body,
            )
        except httpx.TimeoutException as exc:
            raise PlantainTimeoutError(f"HTTP request to {path} timed out: {exc}") from exc
        except httpx.HTTPError as exc:
            raise PlantainError(f"HTTP request to {path} failed: {exc}") from exc

    def _request_json(self, method: str, path: str, *, json_body: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._decode_json(self._request(method, path, json_body=json_body))

    def _download(self, path: str) -> tuple[bytes, str]:
        return self._decode_bytes(self._request("GET", path))

    def _poll_job(
        self,
        status_path: str,
        fetch: Any,
        *,
        initial_job: _JobT | None = None,
        poll_interval: float | None = None,
        timeout: float,
    ) -> _JobT:
        interval, deadline = self._resolve_poll_params(poll_interval, timeout, timeout)
        job: _JobT = initial_job if initial_job is not None else fetch()
        while True:
            delay = self._next_poll_delay(job, status_path, deadline, interval)
            if delay is None:
                return job
            if delay > 0:
                time.sleep(delay)
            job = fetch()

    def get_account(self) -> Account:
        """Return account details, credit balance, pricing packs, and recent credit changes."""
        return Account.from_dict(self._request_json("GET", "/v1/account"))

    def submit_image(
        self,
        prompt: str,
        *,
        aspect_ratio: ImageAspectRatio = "1:1",
        tier: ImageTier = "standard",
    ) -> ImageJob:
        """Submit an image generation job (POST /v1/images, costs 1 credit)."""
        data = self._request_json(
            "POST",
            "/v1/images",
            json_body=self._image_payload(prompt, aspect_ratio, tier),
        )
        return ImageJob.from_dict(data)

    def get_image(self, job_id: str) -> ImageJob:
        """Fetch current status of an image job (GET /v1/images/{id})."""
        return ImageJob.from_dict(self._request_json("GET", self._image_path(job_id)))

    def wait_for_image(
        self,
        job_id: str,
        *,
        poll_interval: float | None = None,
        timeout: float | None = None,
    ) -> ImageJob:
        """Poll GET /v1/images/{id} until the image job succeeds or fails."""
        limit = self._image_timeout if timeout is None else timeout
        return self._poll_job(
            self._image_path(job_id),
            lambda: self.get_image(job_id),
            poll_interval=poll_interval,
            timeout=limit,
        )

    def download_image(self, job_id: str) -> bytes:
        """Download the generated PNG bytes (GET /v1/images/{id}/content)."""
        data, _ = self._download(f"{self._image_path(job_id)}/content")
        return data

    def generate_image(
        self,
        prompt: str,
        *,
        aspect_ratio: ImageAspectRatio = "1:1",
        tier: ImageTier = "standard",
        poll_interval: float | None = None,
        timeout: float | None = None,
    ) -> GeneratedImage:
        """Submit an image job, poll until ready, and download the PNG."""
        submitted = self.submit_image(prompt, aspect_ratio=aspect_ratio, tier=tier)
        limit = self._image_timeout if timeout is None else timeout
        finished = self._poll_job(
            self._image_path(submitted.id),
            lambda: self.get_image(submitted.id),
            initial_job=submitted,
            poll_interval=poll_interval,
            timeout=limit,
        )
        data, content_type = self._download(f"{self._image_path(finished.id)}/content")
        return GeneratedImage(
            job=self._merge_submitted(submitted, finished),
            data=data,
            content_type=content_type,
        )

    def submit_video(
        self,
        prompt: str,
        *,
        duration_s: VideoDuration = 8,
        aspect_ratio: VideoAspectRatio = "16:9",
        resolution: VideoResolution = "720p",
    ) -> VideoJob:
        """Submit a video generation job (POST /v1/videos, costs 8 credits)."""
        data = self._request_json(
            "POST",
            "/v1/videos",
            json_body=self._video_payload(prompt, duration_s, aspect_ratio, resolution),
        )
        return VideoJob.from_dict(data)

    def get_video(self, job_id: str) -> VideoJob:
        """Fetch current status of a video job (GET /v1/videos/{id})."""
        return VideoJob.from_dict(self._request_json("GET", self._video_path(job_id)))

    def wait_for_video(
        self,
        job_id: str,
        *,
        poll_interval: float | None = None,
        timeout: float | None = None,
    ) -> VideoJob:
        """Poll GET /v1/videos/{id} until the video job succeeds or fails."""
        limit = self._video_timeout if timeout is None else timeout
        return self._poll_job(
            self._video_path(job_id),
            lambda: self.get_video(job_id),
            poll_interval=poll_interval,
            timeout=limit,
        )

    def download_video(self, job_id: str) -> bytes:
        """Download the generated MP4 bytes (GET /v1/videos/{id}/content)."""
        data, _ = self._download(f"{self._video_path(job_id)}/content")
        return data

    def generate_video(
        self,
        prompt: str,
        *,
        duration_s: VideoDuration = 8,
        aspect_ratio: VideoAspectRatio = "16:9",
        resolution: VideoResolution = "720p",
        poll_interval: float | None = None,
        timeout: float | None = None,
    ) -> GeneratedVideo:
        """Submit a video job, poll until ready, and download the MP4."""
        submitted = self.submit_video(
            prompt,
            duration_s=duration_s,
            aspect_ratio=aspect_ratio,
            resolution=resolution,
        )
        limit = self._video_timeout if timeout is None else timeout
        finished = self._poll_job(
            self._video_path(submitted.id),
            lambda: self.get_video(submitted.id),
            initial_job=submitted,
            poll_interval=poll_interval,
            timeout=limit,
        )
        data, content_type = self._download(f"{self._video_path(finished.id)}/content")
        return GeneratedVideo(
            job=self._merge_submitted(submitted, finished),
            data=data,
            content_type=content_type,
        )


class AsyncPlantain(_BaseClient):
    """Asynchronous client for the Plantain HTTP API."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str | None = None,
        poll_interval: float = 2.0,
        image_timeout: float = 600.0,
        video_timeout: float = 900.0,
        request_timeout: float = 60.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(
            api_key,
            base_url=base_url,
            poll_interval=poll_interval,
            image_timeout=image_timeout,
            video_timeout=video_timeout,
            request_timeout=request_timeout,
        )
        self._owns_client = http_client is None
        self._client = (
            http_client if http_client is not None else httpx.AsyncClient(timeout=self._request_timeout)
        )

    async def __aenter__(self) -> AsyncPlantain:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _request(self, method: str, path: str, *, json_body: dict[str, Any] | None = None) -> httpx.Response:
        try:
            return await self._client.request(
                method,
                f"{self._base_url}{path}",
                headers=self._headers,
                json=json_body,
            )
        except httpx.TimeoutException as exc:
            raise PlantainTimeoutError(f"HTTP request to {path} timed out: {exc}") from exc
        except httpx.HTTPError as exc:
            raise PlantainError(f"HTTP request to {path} failed: {exc}") from exc

    async def _request_json(
        self, method: str, path: str, *, json_body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        return self._decode_json(await self._request(method, path, json_body=json_body))

    async def _download(self, path: str) -> tuple[bytes, str]:
        return self._decode_bytes(await self._request("GET", path))

    async def _poll_job(
        self,
        status_path: str,
        fetch: Any,
        *,
        initial_job: _JobT | None = None,
        poll_interval: float | None = None,
        timeout: float,
    ) -> _JobT:
        interval, deadline = self._resolve_poll_params(poll_interval, timeout, timeout)
        job: _JobT = initial_job if initial_job is not None else await fetch()
        while True:
            delay = self._next_poll_delay(job, status_path, deadline, interval)
            if delay is None:
                return job
            if delay > 0:
                await asyncio.sleep(delay)
            job = await fetch()

    async def get_account(self) -> Account:
        """Return account details, credit balance, pricing packs, and recent credit changes."""
        return Account.from_dict(await self._request_json("GET", "/v1/account"))

    async def submit_image(
        self,
        prompt: str,
        *,
        aspect_ratio: ImageAspectRatio = "1:1",
        tier: ImageTier = "standard",
    ) -> ImageJob:
        """Submit an image generation job (POST /v1/images, costs 1 credit)."""
        data = await self._request_json(
            "POST",
            "/v1/images",
            json_body=self._image_payload(prompt, aspect_ratio, tier),
        )
        return ImageJob.from_dict(data)

    async def get_image(self, job_id: str) -> ImageJob:
        """Fetch current status of an image job (GET /v1/images/{id})."""
        return ImageJob.from_dict(await self._request_json("GET", self._image_path(job_id)))

    async def wait_for_image(
        self,
        job_id: str,
        *,
        poll_interval: float | None = None,
        timeout: float | None = None,
    ) -> ImageJob:
        """Poll GET /v1/images/{id} until the image job succeeds or fails."""
        limit = self._image_timeout if timeout is None else timeout
        return await self._poll_job(
            self._image_path(job_id),
            lambda: self.get_image(job_id),
            poll_interval=poll_interval,
            timeout=limit,
        )

    async def download_image(self, job_id: str) -> bytes:
        """Download the generated PNG bytes (GET /v1/images/{id}/content)."""
        data, _ = await self._download(f"{self._image_path(job_id)}/content")
        return data

    async def generate_image(
        self,
        prompt: str,
        *,
        aspect_ratio: ImageAspectRatio = "1:1",
        tier: ImageTier = "standard",
        poll_interval: float | None = None,
        timeout: float | None = None,
    ) -> GeneratedImage:
        """Submit an image job, poll until ready, and download the PNG."""
        submitted = await self.submit_image(prompt, aspect_ratio=aspect_ratio, tier=tier)
        limit = self._image_timeout if timeout is None else timeout
        finished = await self._poll_job(
            self._image_path(submitted.id),
            lambda: self.get_image(submitted.id),
            initial_job=submitted,
            poll_interval=poll_interval,
            timeout=limit,
        )
        data, content_type = await self._download(f"{self._image_path(finished.id)}/content")
        return GeneratedImage(
            job=self._merge_submitted(submitted, finished),
            data=data,
            content_type=content_type,
        )

    async def submit_video(
        self,
        prompt: str,
        *,
        duration_s: VideoDuration = 8,
        aspect_ratio: VideoAspectRatio = "16:9",
        resolution: VideoResolution = "720p",
    ) -> VideoJob:
        """Submit a video generation job (POST /v1/videos, costs 8 credits)."""
        data = await self._request_json(
            "POST",
            "/v1/videos",
            json_body=self._video_payload(prompt, duration_s, aspect_ratio, resolution),
        )
        return VideoJob.from_dict(data)

    async def get_video(self, job_id: str) -> VideoJob:
        """Fetch current status of a video job (GET /v1/videos/{id})."""
        return VideoJob.from_dict(await self._request_json("GET", self._video_path(job_id)))

    async def wait_for_video(
        self,
        job_id: str,
        *,
        poll_interval: float | None = None,
        timeout: float | None = None,
    ) -> VideoJob:
        """Poll GET /v1/videos/{id} until the video job succeeds or fails."""
        limit = self._video_timeout if timeout is None else timeout
        return await self._poll_job(
            self._video_path(job_id),
            lambda: self.get_video(job_id),
            poll_interval=poll_interval,
            timeout=limit,
        )

    async def download_video(self, job_id: str) -> bytes:
        """Download the generated MP4 bytes (GET /v1/videos/{id}/content)."""
        data, _ = await self._download(f"{self._video_path(job_id)}/content")
        return data

    async def generate_video(
        self,
        prompt: str,
        *,
        duration_s: VideoDuration = 8,
        aspect_ratio: VideoAspectRatio = "16:9",
        resolution: VideoResolution = "720p",
        poll_interval: float | None = None,
        timeout: float | None = None,
    ) -> GeneratedVideo:
        """Submit a video job, poll until ready, and download the MP4."""
        submitted = await self.submit_video(
            prompt,
            duration_s=duration_s,
            aspect_ratio=aspect_ratio,
            resolution=resolution,
        )
        limit = self._video_timeout if timeout is None else timeout
        finished = await self._poll_job(
            self._video_path(submitted.id),
            lambda: self.get_video(submitted.id),
            initial_job=submitted,
            poll_interval=poll_interval,
            timeout=limit,
        )
        data, content_type = await self._download(f"{self._video_path(finished.id)}/content")
        return GeneratedVideo(
            job=self._merge_submitted(submitted, finished),
            data=data,
            content_type=content_type,
        )


PlantainClient = Plantain
AsyncPlantainClient = AsyncPlantain
