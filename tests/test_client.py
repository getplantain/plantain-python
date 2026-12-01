"""Unit tests for the Plantain Python SDK against a local mock HTTP server."""
from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from plantain import (
    AsyncPlantain,
    AuthenticationError,
    ConflictError,
    GoneError,
    InsufficientCreditsError,
    JobFailedError,
    NotFoundError,
    Plantain,
    PlantainClient,
    PlantainError,
    PlantainTimeoutError,
    RateLimitError,
    ValidationError,
)

FAKE_PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRfake-png-bytes"
FAKE_MP4 = b"\x00\x00\x00\x18ftypmp42fake-mp4-bytes"


class MockState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.polls: dict[str, int] = {}
        self.requests: list[tuple[str, str, Any]] = []


def start_mock_server() -> tuple[ThreadingHTTPServer, str, MockState]:
    state = MockState()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _send_json(self, status: int, payload: Any, headers: dict[str, str] | None = None) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def _send_bytes(self, status: int, content_type: str, data: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "private, max-age=86400")
            self.end_headers()
            self.wfile.write(data)

        def _read_json(self) -> Any:
            length = int(self.headers.get("Content-Length") or 0)
            if length == 0:
                return None
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def _check_auth(self) -> bool:
            if self.headers.get("Authorization") != "Bearer test-key":
                self._send_json(401, {"detail": "Missing or invalid API key."})
                return False
            return True

        def do_GET(self) -> None:  # noqa: N802
            if not self._check_auth():
                return

            with state.lock:
                state.requests.append(("GET", self.path, None))

            if self.path == "/v1/account":
                self._send_json(
                    200,
                    {
                        "name": "Test User",
                        "credits": 42,
                        "credits_expire_at": 1800000000.0,
                        "tiers": ["standard"],
                        "price_per_image": {"eur": 0.02},
                        "credits_per_video": 8,
                        "packs": [
                            {"credits": 1000, "price": {"eur": 20.0}, "per_image": {"eur": 0.02}},
                            {"credits": 5500, "price": {"eur": 100.0}, "per_image": {"eur": 0.018}},
                            {"credits": 31000, "price": {"eur": 500.0}, "per_image": {"eur": 0.016}},
                        ],
                        "recent_credit_changes": [
                            {
                                "created_at": 1700000000.0,
                                "delta": -1,
                                "reason": "job",
                                "job_id": "img_123",
                                "amount_minor": None,
                                "currency": None,
                            }
                        ],
                    },
                )
                return

            if self.path == "/v1/images/img_123":
                with state.lock:
                    count = state.polls.get("img_123", 0) + 1
                    state.polls["img_123"] = count
                if count == 1:
                    self._send_json(
                        200,
                        {
                            "id": "img_123",
                            "status": "running",
                            "aspect_ratio": "16:9",
                            "created_at": 1700000000.0,
                            "finished_at": None,
                            "tier": "standard",
                            "queue_position": 0,
                            "estimated_wait_s": 15,
                        },
                    )
                else:
                    self._send_json(
                        200,
                        {
                            "id": "img_123",
                            "status": "succeeded",
                            "aspect_ratio": "16:9",
                            "created_at": 1700000000.0,
                            "finished_at": 1700000018.0,
                            "tier": "standard",
                            "image_url": "http://127.0.0.1/v1/images/img_123/content",
                        },
                    )
                return

            if self.path == "/v1/images/img_fail":
                self._send_json(
                    200,
                    {
                        "id": "img_fail",
                        "status": "failed",
                        "aspect_ratio": "1:1",
                        "created_at": 1700000000.0,
                        "finished_at": 1700000005.0,
                        "tier": "standard",
                        "error": "Safety refusal",
                    },
                )
                return

            if self.path == "/v1/images/img_slow":
                self._send_json(
                    200,
                    {
                        "id": "img_slow",
                        "status": "queued",
                        "aspect_ratio": "1:1",
                        "created_at": 1700000000.0,
                        "finished_at": None,
                        "tier": "standard",
                        "queue_position": 3,
                        "estimated_wait_s": 180,
                    },
                )
                return

            if self.path == "/v1/images/img_123/content" or self.path == "/v1/images/img_now/content":
                self._send_bytes(200, "image/png", FAKE_PNG)
                return

            if self.path == "/v1/images/img_slow/content":
                self._send_json(409, {"detail": "Image is not ready (status: queued)."})
                return

            if self.path == "/v1/images/img_gone/content":
                self._send_json(410, {"detail": "Image is no longer available."})
                return

            if self.path == "/v1/images/missing":
                self._send_json(404, {"detail": "No such image job."})
                return

            if self.path == "/v1/videos/vid_123":
                with state.lock:
                    count = state.polls.get("vid_123", 0) + 1
                    state.polls["vid_123"] = count
                if count == 1:
                    self._send_json(
                        200,
                        {
                            "id": "vid_123",
                            "status": "running",
                            "aspect_ratio": "9:16",
                            "created_at": 1700000000.0,
                            "finished_at": None,
                            "media": "video",
                            "duration_s": 6,
                            "resolution": "1080p",
                            "credits": 8,
                            "queue_position": 0,
                            "estimated_wait_s": 90,
                        },
                    )
                else:
                    self._send_json(
                        200,
                        {
                            "id": "vid_123",
                            "status": "succeeded",
                            "aspect_ratio": "9:16",
                            "created_at": 1700000000.0,
                            "finished_at": 1700000050.0,
                            "media": "video",
                            "duration_s": 6,
                            "resolution": "1080p",
                            "credits": 8,
                            "video_url": "http://127.0.0.1/v1/videos/vid_123/content",
                        },
                    )
                return

            if self.path == "/v1/videos/vid_123/content":
                self._send_bytes(200, "video/mp4", FAKE_MP4)
                return

            if self.path == "/v1/videos/vid_fail":
                self._send_json(
                    200,
                    {
                        "id": "vid_fail",
                        "status": "failed",
                        "aspect_ratio": "16:9",
                        "created_at": 1700000000.0,
                        "finished_at": 1700000010.0,
                        "media": "video",
                        "duration_s": 8,
                        "resolution": "720p",
                        "credits": 8,
                        "error": "Generation timed out",
                    },
                )
                return

            self._send_json(404, {"detail": "Not found."})

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_auth():
                return

            body = self._read_json()
            with state.lock:
                state.requests.append(("POST", self.path, body))

            if self.path == "/v1/images":
                prompt = (body or {}).get("prompt", "")
                if not prompt.strip():
                    self._send_json(422, {"detail": "Write a prompt first."})
                    return
                if prompt == "trigger-pydantic-422":
                    self._send_json(
                        422,
                        {"detail": [{"type": "literal_error", "loc": ["body", "aspect_ratio"], "msg": "bad value"}]},
                    )
                    return
                if prompt == "trigger-402":
                    self._send_json(
                        402,
                        {"detail": "No credits left. Buy more on your account page or with POST /v1/billing/checkout."},
                    )
                    return
                if prompt == "trigger-429":
                    self._send_json(
                        429,
                        {"detail": "We're at capacity for images right now, so this one was not accepted."},
                        headers={"Retry-After": "120"},
                    )
                    return

                job_map = {
                    "trigger-fail": "img_fail",
                    "trigger-slow": "img_slow",
                    "trigger-immediate": "img_now",
                }
                job_id = job_map.get(prompt, "img_123")
                with state.lock:
                    state.polls[job_id] = 0
                status = "succeeded" if job_id == "img_now" else "queued"
                payload: dict[str, Any] = {
                    "id": job_id,
                    "status": status,
                    "aspect_ratio": body.get("aspect_ratio", "1:1"),
                    "created_at": 1700000000.0,
                    "finished_at": 1700000001.0 if status == "succeeded" else None,
                    "tier": body.get("tier", "standard"),
                    "expected_wait": "usually under a minute, up to 1 hour at busy times",
                    "credits_left": 41,
                }
                if status == "succeeded":
                    payload["image_url"] = f"http://127.0.0.1/v1/images/{job_id}/content"
                else:
                    payload["queue_position"] = 1
                    payload["estimated_wait_s"] = 45
                self._send_json(202, payload)
                return

            if self.path == "/v1/videos":
                prompt = (body or {}).get("prompt", "")
                if prompt == "trigger-402":
                    self._send_json(402, {"detail": "A video costs 8 credits and you have fewer left."})
                    return
                job_id = "vid_fail" if prompt == "trigger-fail" else "vid_123"
                with state.lock:
                    state.polls[job_id] = 0
                self._send_json(
                    202,
                    {
                        "id": job_id,
                        "status": "queued",
                        "aspect_ratio": body.get("aspect_ratio", "16:9"),
                        "created_at": 1700000000.0,
                        "finished_at": None,
                        "media": "video",
                        "duration_s": body.get("duration_s", 8),
                        "resolution": body.get("resolution", "720p"),
                        "credits": 8,
                        "expected_wait": "usually 1 to 3 minutes, up to 1 hour at busy times",
                        "credits_left": 34,
                        "queue_position": 0,
                        "estimated_wait_s": 150,
                    },
                )
                return

            self._send_json(404, {"detail": "Not found."})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}", state


@pytest.fixture
def mock_api():
    server, base_url, state = start_mock_server()
    try:
        yield base_url, state
    finally:
        server.shutdown()
        server.server_close()


def test_client_config_and_env(monkeypatch: pytest.MonkeyPatch, mock_api: tuple[str, MockState]) -> None:
    base_url, _ = mock_api
    monkeypatch.delenv("PLANTAIN_API_KEY", raising=False)
    monkeypatch.delenv("PLANTAIN_API_URL", raising=False)

    with pytest.raises(AuthenticationError):
        Plantain()
    with pytest.raises(AuthenticationError):
        Plantain("   ")
    with pytest.raises(ValueError):
        Plantain("test-key", poll_interval=-1)
    with pytest.raises(ValueError):
        Plantain("test-key", image_timeout=0)

    monkeypatch.setenv("PLANTAIN_API_KEY", "  test-key  ")
    monkeypatch.setenv("PLANTAIN_API_URL", f"{base_url}/")
    with PlantainClient() as client:
        assert client.base_url == base_url
        account = client.get_account()
        assert account.credits == 42


def test_get_account(mock_api: tuple[str, MockState]) -> None:
    base_url, _ = mock_api
    with Plantain("test-key", base_url=base_url) as client:
        account = client.get_account()

    assert account.name == "Test User"
    assert account.credits == 42
    assert account.credits_expire_at == 1800000000.0
    assert account.tiers == ["standard"]
    assert account.price_per_image == {"eur": 0.02}
    assert account.credits_per_video == 8
    assert len(account.packs) == 3
    assert account.packs[1].credits == 5500
    assert account.packs[1].per_image == {"eur": 0.018}
    assert len(account.recent_credit_changes) == 1
    assert account.recent_credit_changes[0].delta == -1
    assert account.recent_credit_changes[0].reason == "job"


def test_generate_image_end_to_end_and_save(mock_api: tuple[str, MockState], tmp_path: Path) -> None:
    base_url, state = mock_api
    with Plantain("test-key", base_url=base_url, poll_interval=0.01) as client:
        result = client.generate_image("a bright green plantain", aspect_ratio="16:9")

    assert result.job.id == "img_123"
    assert result.job.status == "succeeded"
    assert result.job.aspect_ratio == "16:9"
    assert result.job.tier == "standard"
    assert result.job.credits_left == 41
    assert result.job.expected_wait == "usually under a minute, up to 1 hour at busy times"
    assert result.job.image_url is not None
    assert result.content_type == "image/png"
    assert result.data == FAKE_PNG

    out_file = result.save(tmp_path / "nested" / "plantain.png")
    assert out_file.read_bytes() == FAKE_PNG

    post_req = next(r for r in state.requests if r[0] == "POST" and r[1] == "/v1/images")
    assert post_req[2] == {"prompt": "a bright green plantain", "aspect_ratio": "16:9", "tier": "standard"}


def test_generate_image_immediate_success_skips_poll(mock_api: tuple[str, MockState]) -> None:
    base_url, state = mock_api
    with Plantain("test-key", base_url=base_url, poll_interval=0.01) as client:
        result = client.generate_image("trigger-immediate")

    assert result.job.id == "img_now"
    assert result.data == FAKE_PNG
    get_status_calls = [r for r in state.requests if r[0] == "GET" and r[1] == "/v1/images/img_now"]
    assert get_status_calls == []


def test_generate_video_end_to_end_and_save(mock_api: tuple[str, MockState], tmp_path: Path) -> None:
    base_url, state = mock_api
    with Plantain("test-key", base_url=base_url, poll_interval=0.01) as client:
        result = client.generate_video(
            "ocean waves at sunset",
            duration_s=6,
            aspect_ratio="9:16",
            resolution="1080p",
        )

    assert result.job.id == "vid_123"
    assert result.job.status == "succeeded"
    assert result.job.media == "video"
    assert result.job.duration_s == 6
    assert result.job.aspect_ratio == "9:16"
    assert result.job.resolution == "1080p"
    assert result.job.credits == 8
    assert result.job.credits_left == 34
    assert result.job.video_url is not None
    assert result.content_type == "video/mp4"
    assert result.data == FAKE_MP4

    out_file = result.save(tmp_path / "waves.mp4")
    assert out_file.read_bytes() == FAKE_MP4

    post_req = next(r for r in state.requests if r[0] == "POST" and r[1] == "/v1/videos")
    assert post_req[2] == {
        "prompt": "ocean waves at sunset",
        "duration_s": 6,
        "aspect_ratio": "9:16",
        "resolution": "1080p",
    }


def test_low_level_submit_poll_download(mock_api: tuple[str, MockState]) -> None:
    base_url, _ = mock_api
    with Plantain("test-key", base_url=base_url, poll_interval=0.01) as client:
        submitted_img = client.submit_image("lighthouse")
        assert submitted_img.status == "queued"
        assert submitted_img.queue_position == 1
        assert submitted_img.estimated_wait_s == 45.0
        done_img = client.wait_for_image(submitted_img.id)
        assert done_img.status == "succeeded"
        assert client.download_image(done_img.id) == FAKE_PNG

        submitted_vid = client.submit_video("surf", duration_s=4, aspect_ratio="16:9", resolution="720p")
        assert submitted_vid.status == "queued"
        done_vid = client.wait_for_video(submitted_vid.id)
        assert done_vid.status == "succeeded"
        assert client.download_video(done_vid.id) == FAKE_MP4


def test_http_and_job_errors(mock_api: tuple[str, MockState]) -> None:
    base_url, _ = mock_api
    with Plantain("test-key", base_url=base_url, poll_interval=0.01) as client:
        with pytest.raises(InsufficientCreditsError) as exc_402:
            client.generate_image("trigger-402")
        assert isinstance(exc_402.value, PlantainError)
        assert exc_402.value.status_code == 402

        with pytest.raises(InsufficientCreditsError):
            client.generate_video("trigger-402")

        with pytest.raises(RateLimitError) as exc_429:
            client.generate_image("trigger-429")
        assert exc_429.value.status_code == 429
        assert exc_429.value.retry_after == 120

        with pytest.raises(ValidationError) as exc_422_str:
            client.submit_image("   ")
        assert exc_422_str.value.status_code == 422
        assert "Write a prompt first." in str(exc_422_str.value)

        with pytest.raises(ValidationError) as exc_422_list:
            client.submit_image("trigger-pydantic-422")
        assert exc_422_list.value.status_code == 422
        assert isinstance(exc_422_list.value.detail, list)

        with pytest.raises(NotFoundError) as exc_404:
            client.get_image("missing")
        assert exc_404.value.status_code == 404

        with pytest.raises(ConflictError) as exc_409:
            client.download_image("img_slow")
        assert exc_409.value.status_code == 409

        with pytest.raises(GoneError) as exc_410:
            client.download_image("img_gone")
        assert exc_410.value.status_code == 410

        with pytest.raises(JobFailedError) as exc_fail:
            client.generate_image("trigger-fail")
        assert "Safety refusal" in str(exc_fail.value)
        assert exc_fail.value.job.id == "img_fail"

        with pytest.raises(JobFailedError) as exc_vid_fail:
            client.generate_video("trigger-fail")
        assert "Generation timed out" in str(exc_vid_fail.value)

        with pytest.raises(PlantainTimeoutError) as exc_timeout:
            client.generate_image("trigger-slow", timeout=0.05)
        assert exc_timeout.value.job.id == "img_slow"

    with Plantain("wrong-key", base_url=base_url) as bad_client:
        with pytest.raises(AuthenticationError) as exc_401:
            bad_client.get_account()
        assert exc_401.value.status_code == 401


def test_custom_http_client_not_closed(mock_api: tuple[str, MockState]) -> None:
    base_url, _ = mock_api
    external = httpx.Client()
    try:
        with Plantain("test-key", base_url=base_url, http_client=external) as client:
            assert client.get_account().credits == 42
        assert not external.is_closed
    finally:
        external.close()


def test_save_relative_path_and_connection_error(
    mock_api: tuple[str, MockState],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    base_url, _ = mock_api
    monkeypatch.chdir(tmp_path)
    with Plantain("test-key", base_url=base_url, poll_interval=0.01) as client:
        result = client.generate_image("trigger-immediate")
        saved = result.save("out.png")
        assert saved == Path("out.png")
        assert saved.read_bytes() == FAKE_PNG

    # Connect to a closed port -> wrapped as PlantainError
    server = ThreadingHTTPServer(("127.0.0.1", 0), lambda *a: None)
    closed_port = server.server_address[1]
    server.server_close()
    with Plantain("test-key", base_url=f"http://127.0.0.1:{closed_port}") as client:
        with pytest.raises(PlantainError):
            client.get_account()


def test_async_client_end_to_end(mock_api: tuple[str, MockState], tmp_path: Path) -> None:
    base_url, _ = mock_api

    async def run() -> None:
        async with AsyncPlantain("test-key", base_url=base_url, poll_interval=0.01) as client:
            account = await client.get_account()
            assert account.credits == 42

            img = await client.generate_image("async plantain", aspect_ratio="4:3")
            assert img.data == FAKE_PNG
            assert img.job.credits_left == 41
            assert img.save(tmp_path / "async.png").read_bytes() == FAKE_PNG

            vid = await client.generate_video("async waves", duration_s=6, aspect_ratio="9:16", resolution="1080p")
            assert vid.data == FAKE_MP4
            assert vid.job.credits_left == 34

            with pytest.raises(RateLimitError) as exc_429:
                await client.generate_image("trigger-429")
            assert exc_429.value.retry_after == 120

            with pytest.raises(JobFailedError):
                await client.generate_image("trigger-fail")

            with pytest.raises(PlantainTimeoutError):
                await client.generate_image("trigger-slow", timeout=0.05)

    asyncio.run(run())
