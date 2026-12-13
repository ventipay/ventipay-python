from __future__ import annotations

import inspect
import json
from collections.abc import Callable
from typing import Any

import anyio
import httpx
import pytest

from ventipay import AsyncVentiPay, VentiPay, _client

# A failure the client retries at once instead of backing off.
RETRY_NOW = {"retry-after": "0"}

Answer = dict[str, Any] | Exception | Callable[[httpx.Request], httpx.Response]


class Sent:
    """A request as it left the client."""

    def __init__(self, request: httpx.Request) -> None:
        self.url = f"{request.url.scheme}://{request.url.netloc.decode()}{request.url.raw_path.decode()}"
        self.path = request.url.raw_path.decode().partition("?")[0]
        self.search = request.url.raw_path.decode().partition("?")[2]
        self.method = request.method
        # By name in lower case, which is how they travel.
        self.headers = dict(request.headers)
        self.content = request.content
        is_json = self.headers.get("content-type", "").startswith("application/json")
        self.body = json.loads(self.content) if self.content and is_json else None
        self.timeout = request.extensions.get("timeout")


class Script:
    """A server that answers from a script, one entry per request, and records what it was sent."""

    def __init__(self, *answers: Answer) -> None:
        self.answers = list(answers)
        self.sent: list[Sent] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(Sent(request))
        if not self.answers:
            raise AssertionError(f"unexpected request #{len(self.sent)}: {request.method} {request.url}")
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if callable(answer):
            return answer(request)
        body = answer.get("body")
        content = b"" if body is None else (body if isinstance(body, str) else json.dumps(body)).encode()
        return httpx.Response(answer.get("status", 200), headers=answer.get("headers"), content=content)


class Sync:
    """The client as most code uses it."""

    kind = "sync"

    def client(self, *answers: Answer, **options: Any) -> tuple[Any, list[Sent]]:
        script = Script(*answers)
        http_client = httpx.Client(transport=httpx.MockTransport(script))
        return VentiPay(options.pop("api_key", "key_test_123"), http_client=http_client, **options), script.sent

    def run(self, value: Any) -> Any:
        return value

    def items(self, listing: Any) -> list[Any]:
        return list(listing)


class Async:
    """The asynchronous client, driven to the end of each call so one test covers every client."""

    kind = "async"

    def __init__(self, backend: str) -> None:
        self.backend = backend

    def client(self, *answers: Answer, **options: Any) -> tuple[Any, list[Sent]]:
        script = Script(*answers)
        http_client = httpx.AsyncClient(transport=httpx.MockTransport(script))
        return AsyncVentiPay(options.pop("api_key", "key_test_123"), http_client=http_client, **options), script.sent

    def run(self, value: Any) -> Any:
        if not inspect.isawaitable(value):
            return value

        async def wait() -> Any:
            return await value

        return anyio.run(wait, backend=self.backend)

    def items(self, listing: Any) -> list[Any]:
        async def collect() -> list[Any]:
            return [item async for item in listing]

        return anyio.run(collect, backend=self.backend)


@pytest.fixture(params=[Sync(), Async("asyncio"), Async("trio")], ids=["sync", "asyncio", "trio"])
def api(request: pytest.FixtureRequest) -> Any:
    return request.param


@pytest.fixture(autouse=True)
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The waits of a call, in the order they were asked for, each one over at once and with no jitter."""
    recorded: list[float] = []

    async def record(seconds: float) -> None:
        recorded.append(seconds)

    monkeypatch.setattr(_client, "_sleep", recorded.append)
    monkeypatch.setattr(_client, "_async_sleep", record)
    monkeypatch.setattr(_client, "_jitter", lambda: 0.0)
    return recorded
