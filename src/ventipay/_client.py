"""
The HTTP core every resource method goes through: authentication, JSON,
timeouts, and retries that cannot run an operation twice.

Every write (anything but GET) is sent with an `Idempotency-Key`, so a retry
after a timeout or a dropped connection gets the first attempt's answer
instead of creating a second payment. Pass your own key to make a retry of
yours, in another process or after a crash, safe in the same way.
"""

from __future__ import annotations

import base64
import json
import math
import platform
import random
import re
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from types import TracebackType
from typing import Any, Literal
from urllib.parse import urlsplit

import anyio
import httpx
from typing_extensions import NotRequired, Self, TypedDict

from ._errors import (
    VentiPayConnectionError,
    VentiPayError,
    VentiPayTimeoutError,
    VentiPayUnknownError,
    error_from_response,
)
from ._json import EMPTY, as_dict, as_list, parse
from ._params import UploadFile
from ._query import Query, iso_datetime, serialize_query
from ._version import VERSION

HTTPMethod = Literal["GET", "POST", "PUT", "PATCH", "DELETE"]


class AppInfo(TypedDict):
    """Your integration, appended to the `User-Agent`."""

    name: str
    version: NotRequired[str]


class RequestOptions(TypedDict, total=False):
    idempotency_key: str
    """Makes this request safe to send again: the API runs it once per key. Generated for writes when omitted."""
    timeout: float
    """Overrides the client's timeout for this request, in seconds."""
    max_retries: int
    """Overrides the client's retries for this request."""
    headers: Mapping[str, str]
    """Extra headers for this request."""


@dataclass(frozen=True)
class LastResponse:
    """What the API answered with, kept next to the parsed object."""

    status: int
    headers: Mapping[str, str]
    request_id: str | None
    """`X-Request-Id`: quote it when asking Venti about a request."""
    idempotent_replayed: bool
    """True when the answer is the stored one of an earlier request with the same idempotency key."""


class _Object(dict[str, Any]):
    __slots__ = ("last_response",)
    last_response: LastResponse


class _Array(list[Any]):
    __slots__ = ("last_response",)
    last_response: LastResponse


def last_response(answer: object) -> LastResponse:
    """
    The HTTP response an object of the API came in:

        customer = venti.customers.retrieve("cus_...")
        last_response(customer).request_id
    """
    response = getattr(answer, "last_response", None)
    if not isinstance(response, LastResponse):
        raise VentiPayError("last_response takes what a method of the client returned: an object, or a page of a list")
    return response


DEFAULT_BASE_URL = "https://api.ventipay.com/v1"
DEFAULT_TIMEOUT_SECONDS = 60.0
DEFAULT_MAX_RETRIES = 2
INITIAL_RETRY_DELAY_SECONDS = 0.5
MAX_RETRY_DELAY_SECONDS = 8.0
MAX_RETRY_AFTER_SECONDS = 60.0
# The first attempt is still running on the server: asking again at once only gets the same answer.
KEY_IN_USE_MIN_DELAY_SECONDS = 2.0
IDEMPOTENCY_KEY_MAX_LENGTH = 255

# A gateway that could not reach the API, or the API shedding load: the request did not run.
RETRYABLE_STATUSES = frozenset({429, 502, 503, 504})
IDEMPOTENCY_KEY_IN_USE = "idempotency_key_in_use"
NO_CONTENT = 204

# What an HTTP header value may carry.
_HEADER_SAFE = re.compile(r"[\x20-\x7E]+")

# Looked up on each use, so a test can put its own in their place.
_monotonic = time.monotonic
_sleep = time.sleep
_async_sleep = anyio.sleep
_jitter = random.random


def _check_timeout(timeout: object) -> float:
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout < 0:
        raise VentiPayError("timeout must be a number of seconds, 0 or more (0 waits without limit)")
    return float(timeout)


def _check_max_retries(max_retries: object) -> int:
    if isinstance(max_retries, bool) or not isinstance(max_retries, int) or max_retries < 0:
        raise VentiPayError("max_retries must be a whole number, 0 or more (0 never retries)")
    return max_retries


def _check_header_value(name: str, value: object) -> str:
    if not isinstance(value, str) or not _HEADER_SAFE.fullmatch(value):
        raise VentiPayError(f"{name} must be a non-empty string of printable ASCII characters")
    return value


def _check_base_url(base_url: object) -> str:
    refusal = VentiPayError(f"base_url must be an http or https URL, got {base_url!r}")
    if not isinstance(base_url, str) or base_url != base_url.strip():
        raise refusal
    try:
        parts = urlsplit(base_url)
        httpx.URL(base_url)
    except (ValueError, httpx.InvalidURL):
        raise refusal from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise refusal
    # A user and password in the URL would be sent in the place of the API key.
    if parts.username is not None or parts.password is not None:
        raise VentiPayError("base_url must not carry a user or a password: the API key is the credential")
    return base_url.rstrip("/")


def _check_http_client(http_client: httpx.Client | httpx.AsyncClient) -> None:
    # httpx puts them in the place of the query string of each request, filters and cursors included.
    if http_client.params:
        raise VentiPayError("http_client must not have query parameters of its own (params)")


def _json_default(value: object) -> str:
    if isinstance(value, datetime):
        return iso_datetime(value, "A date in the body")
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError(f"{type(value).__name__} is not a JSON value")


def _encode(body: object) -> bytes:
    try:
        return json.dumps(body, default=_json_default, allow_nan=False, separators=(",", ":")).encode()
    except (TypeError, ValueError) as error:
        raise VentiPayError(f"The body cannot be sent as JSON: {error}") from error


@dataclass(frozen=True)
class _Answer:
    status: int
    headers: dict[str, str]
    body: object


def _answer_of(response: httpx.Response, content: bytes) -> _Answer:
    headers = {name.lower(): value for name, value in response.headers.items()}
    return _Answer(response.status_code, headers, parse(content))


class _Call:
    """One call of a method: the request every attempt sends, and what to do after each."""

    def __init__(
        self,
        *,
        method: HTTPMethod,
        url: str,
        headers: httpx.Headers,
        content: bytes | None,
        data: dict[str, str] | None,
        files: list[UploadFile] | None,
        timeout: float,
        max_retries: int,
    ) -> None:
        self.method: HTTPMethod = method
        self.url = url
        self.headers = headers
        self.content = content
        self.data = data
        self.files = files
        self.timeout = timeout
        self.max_retries = max_retries
        self.attempt = 0
        # The first attempt that got no answer. If the retries then only find its
        # key still in use, this is the error that says what happened.
        self.lost: VentiPayConnectionError | None = None

    @property
    def is_write(self) -> bool:
        return self.method != "GET"

    @property
    def limit(self) -> float | None:
        """The seconds an attempt may take, or None when it may take any."""
        return self.timeout if self.timeout > 0 else None

    def sending(self) -> dict[str, Any]:
        """The request of every attempt, as httpx takes it."""
        return {
            "method": self.method,
            "url": self.url,
            "headers": self.headers,
            "content": self.content,
            "data": self.data,
            "files": self.files,
            # The API key is the credential, whatever the client the caller gave sends by default.
            "auth": None,
            # No step of the connection waits longer than the attempt may take. The attempt
            # as a whole is held to the limit by each client, in the way open to it.
            "timeout": httpx.Timeout(self.limit),
        }

    def _backoff(self) -> float:
        backoff = min(INITIAL_RETRY_DELAY_SECONDS * 2.0 ** min(self.attempt, 10), MAX_RETRY_DELAY_SECONDS)
        # Jitter: clients that failed together do not come back together.
        return backoff * (0.5 + _jitter() / 2)

    def timed_out(self) -> VentiPayTimeoutError:
        return VentiPayTimeoutError(f"The Venti API did not answer within {self.timeout:g} s")

    def unsendable(self, error: Exception) -> VentiPayError:
        return VentiPayError(f"The request cannot be sent: {error}")

    def after_lost(self, error: VentiPayConnectionError) -> float:
        """How long to wait before trying again an attempt that got no answer, or the error if this was the last."""
        if self.attempt >= self.max_retries:
            raise error
        self.lost = self.lost or error
        delay = self._backoff()
        self.attempt += 1
        return delay

    def after_answer(self, answer: _Answer) -> float | None:
        """How long to wait before asking again, None when the answer is a success, or the error if it is final."""
        if 200 <= answer.status < 300:
            return None

        failure = error_from_response(answer.status, answer.body, answer.headers)
        key_in_use = failure.code == IDEMPOTENCY_KEY_IN_USE
        # A stored answer comes back the same every time, whatever its status.
        replayed = answer.headers.get("idempotent-replayed") == "true"
        retryable = not replayed and (
            answer.status in RETRYABLE_STATUSES
            or key_in_use
            # A write that failed on the server may have done part of its work; a read has not.
            or (isinstance(failure, VentiPayUnknownError) and not self.is_write)
        )
        if self.attempt >= self.max_retries or not retryable:
            raise self.lost if key_in_use and self.lost else failure

        delay = self._backoff()
        seconds = _seconds(answer.headers.get("retry-after"))
        if seconds is not None:
            delay = min(seconds, MAX_RETRY_AFTER_SECONDS)
        elif key_in_use:
            delay = max(delay, KEY_IN_USE_MIN_DELAY_SECONDS)
        self.attempt += 1
        return delay

    def result(self, answer: _Answer) -> Any:
        """What the caller gets for a success, with the response it came in kept beside it."""
        # The API answers a success with JSON, an object or a list. Anything else
        # under a 2xx (a page of a proxy, an answer cut short) is not what the caller
        # was promised, and passing it on as one would hide that until a field is read.
        parsed: object = {} if answer.body is EMPTY and answer.status == NO_CONTENT else answer.body
        fields, items = as_dict(parsed), as_list(parsed)
        result: _Object | _Array
        if fields is not None:
            result = _Object(fields)
        elif items is not None:
            result = _Array(items)
        else:
            carried_out = ". The operation may have been carried out" if self.is_write else ""
            raise VentiPayUnknownError(
                f"The Venti API answered {answer.status} with a body that is not JSON{carried_out}",
                status=answer.status,
                request_id=answer.headers.get("x-request-id"),
                headers=answer.headers,
            )
        result.last_response = LastResponse(
            status=answer.status,
            headers=answer.headers,
            request_id=answer.headers.get("x-request-id"),
            idempotent_replayed=answer.headers.get("idempotent-replayed") == "true",
        )
        return result


def _seconds(retry_after: str | None) -> float | None:
    try:
        seconds = float(retry_after) if retry_after is not None else None
    except ValueError:
        return None
    return seconds if seconds is not None and math.isfinite(seconds) and seconds >= 0 else None


class _BaseClient:
    base_url: str
    timeout: float
    max_retries: int

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        app_info: AppInfo | None = None,
    ) -> None:
        if not isinstance(api_key, str) or api_key.strip() == "":  # pyright: ignore[reportUnnecessaryIsInstance]
            raise VentiPayError('An API key is required: VentiPay("key_...")')
        self.base_url = _check_base_url(base_url)
        self.timeout = _check_timeout(timeout)
        self.max_retries = _check_max_retries(max_retries)
        self._authorization = f"Basic {base64.b64encode(f'{api_key}:'.encode()).decode('ascii')}"
        app = ""
        if app_info:
            app = f" {_check_header_value('app_info.name', app_info.get('name'))}"
            if app_info.get("version"):
                app += f"/{_check_header_value('app_info.version', app_info.get('version'))}"
        self._user_agent = f"ventipay-python/{VERSION} python/{platform.python_version()}{app}"

    def _call(
        self,
        method: HTTPMethod,
        path: str,
        query: Query | None,
        body: object,
        data: dict[str, str] | None,
        files: Sequence[UploadFile] | None,
        request_options: RequestOptions | None,
    ) -> _Call:
        options: RequestOptions = request_options or {}
        is_write = method != "GET"
        is_form = bool(data or files)
        if not is_write and (body is not None or is_form):
            raise VentiPayError("A GET request cannot carry a body: pass its parameters as query")
        if body is not None and is_form:
            raise VentiPayError("A request carries a JSON body or a form, not both")
        timeout = _check_timeout(options.get("timeout", self.timeout))
        max_retries = _check_max_retries(options.get("max_retries", self.max_retries))
        search = serialize_query(query)
        url = f"{self.base_url}{path}{'?' + search if search else ''}"

        headers = httpx.Headers(
            {"Accept": "application/json", "Authorization": self._authorization, "User-Agent": self._user_agent}
        )
        # Set one by one: a header of the caller replaces the client's own however its name is cased.
        for name, value in (options.get("headers") or {}).items():
            headers[name] = _check_header_value(f'The header "{name}"', value)
        # A form (file uploads) is written by httpx, with its multipart header.
        content = None if body is None else _encode(body)
        if content is not None and "Content-Type" not in headers:
            headers["Content-Type"] = "application/json"
        if is_write:
            # One key for every attempt of this call: that is what makes retrying it safe.
            # A caller that set the header itself named the key just the same.
            # An empty one is refused, not replaced: the caller counts on the key it gave.
            given = options.get("idempotency_key", headers.get("Idempotency-Key"))
            idempotency_key = _check_header_value("idempotency_key", str(uuid.uuid4()) if given is None else given)
            if len(idempotency_key) > IDEMPOTENCY_KEY_MAX_LENGTH:
                raise VentiPayError(f"idempotency_key must be at most {IDEMPOTENCY_KEY_MAX_LENGTH} characters")
            headers["Idempotency-Key"] = idempotency_key

        return _Call(
            method=method,
            url=url,
            headers=headers,
            content=content,
            data=data,
            files=list(files) if files else None,
            timeout=timeout,
            max_retries=max_retries,
        )


class APIClient(_BaseClient):
    """
    The client without its resources: `request` sends anything to the API, with
    the authentication, retries and errors of every other call.
    """

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        app_info: AppInfo | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        """
        - `base_url`: the server. Default `https://api.ventipay.com/v1`.
        - `timeout`: seconds an attempt may take. Default 60. `0` waits without limit. Each wait on the network
          (to connect, for the answer to start, for its next piece) ends at the limit, and an answer still
          arriving after it is given up: a slow attempt can end somewhat later than the limit, never run on.
        - `max_retries`: how many times a failed request is tried again. Default 2.
        - `app_info`: your integration, appended to the `User-Agent`: `{"name": "my-plugin", "version": "1.2.0"}`.
        - `http_client`: an `httpx.Client` to use instead of the library's own (a proxy, a test double).
        """
        super().__init__(api_key, base_url=base_url, timeout=timeout, max_retries=max_retries, app_info=app_info)
        if http_client is not None:
            _check_http_client(http_client)
        self._owns_http = http_client is None
        self._http = http_client or httpx.Client()

    def close(self) -> None:
        """Closes the connections the client holds. One it was given stays open: it is its owner's to close."""
        if self._owns_http:
            self._http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        self.close()

    def request(
        self,
        method: HTTPMethod,
        path: str,
        *,
        query: Query | None = None,
        body: object = None,
        data: dict[str, str] | None = None,
        files: Sequence[UploadFile] | None = None,
        request_options: RequestOptions | None = None,
    ) -> Any:
        """
        Sends a request to the API and returns its answer, parsed. `path` goes
        after the base URL (`/checkouts`); `body` is sent as JSON.
        """
        call = self._call(method, path, query, body, data, files, request_options)
        while True:
            try:
                answer = self._attempt(call)
            except VentiPayConnectionError as error:
                _sleep(call.after_lost(error))
                continue
            delay = call.after_answer(answer)
            if delay is None:
                return call.result(answer)
            _sleep(delay)

    def _attempt(self, call: _Call) -> _Answer:
        deadline = None if call.limit is None else _monotonic() + call.limit
        try:
            # A call that blocks cannot be cut short from here, so the limit is looked at as each piece
            # of the answer arrives: one that keeps coming, slowly, is given up once it is past.
            with self._http.stream(**call.sending()) as response:
                pieces: list[bytes] = []
                for piece in response.iter_bytes():
                    pieces.append(piece)
                    if deadline is not None and _monotonic() > deadline:
                        raise call.timed_out()
                return _answer_of(response, b"".join(pieces))
        except httpx.TimeoutException as error:
            raise call.timed_out() from error
        except httpx.RequestError as error:
            raise VentiPayConnectionError("Could not reach the Venti API") from error
        except httpx.InvalidURL as error:
            raise call.unsendable(error) from error


class AsyncAPIClient(_BaseClient):
    """
    The asynchronous client without its resources: `request` sends anything to
    the API, with the authentication, retries and errors of every other call.
    """

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        app_info: AppInfo | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        """
        - `base_url`: the server. Default `https://api.ventipay.com/v1`.
        - `timeout`: seconds an attempt may take, whatever it is waiting for. Default 60. `0` waits without limit.
        - `max_retries`: how many times a failed request is tried again. Default 2.
        - `app_info`: your integration, appended to the `User-Agent`: `{"name": "my-plugin", "version": "1.2.0"}`.
        - `http_client`: an `httpx.AsyncClient` to use instead of the library's own (a proxy, a test double).
        """
        super().__init__(api_key, base_url=base_url, timeout=timeout, max_retries=max_retries, app_info=app_info)
        if http_client is not None:
            _check_http_client(http_client)
        self._owns_http = http_client is None
        self._http = http_client or httpx.AsyncClient()

    async def aclose(self) -> None:
        """Closes the connections the client holds. One it was given stays open: it is its owner's to close."""
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        await self.aclose()

    async def request(
        self,
        method: HTTPMethod,
        path: str,
        *,
        query: Query | None = None,
        body: object = None,
        data: dict[str, str] | None = None,
        files: Sequence[UploadFile] | None = None,
        request_options: RequestOptions | None = None,
    ) -> Any:
        """
        Sends a request to the API and returns its answer, parsed. `path` goes
        after the base URL (`/checkouts`); `body` is sent as JSON.
        """
        call = self._call(method, path, query, body, data, files, request_options)
        while True:
            try:
                answer = await self._attempt(call)
            except VentiPayConnectionError as error:
                await _async_sleep(call.after_lost(error))
                continue
            delay = call.after_answer(answer)
            if delay is None:
                return call.result(answer)
            await _async_sleep(delay)

    async def _attempt(self, call: _Call) -> _Answer:
        try:
            with anyio.fail_after(call.limit):
                response = await self._http.request(**call.sending())
            return _answer_of(response, response.content)
        except (httpx.TimeoutException, TimeoutError) as error:
            raise call.timed_out() from error
        except httpx.RequestError as error:
            raise VentiPayConnectionError("Could not reach the Venti API") from error
        except httpx.InvalidURL as error:
            raise call.unsendable(error) from error
