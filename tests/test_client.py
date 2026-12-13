from __future__ import annotations

import asyncio
import base64
import enum
import json
import math
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

import anyio
import httpx
import pytest

import ventipay
from ventipay import (
    AsyncVentiPay,
    VentiPay,
    VentiPayAuthError,
    VentiPayChargeError,
    VentiPayConnectionError,
    VentiPayError,
    VentiPayIdempotencyError,
    VentiPayInvalidError,
    VentiPayNotFoundError,
    VentiPayRateLimitError,
    VentiPayRequestError,
    VentiPayTimeoutError,
    VentiPayUnknownError,
    _client,
    last_response,
)

from .conftest import RETRY_NOW

UUID = re.compile(r"[0-9a-f-]{36}")
IN_USE = {"status": 409, "body": {"error": {"type": "idempotency_error", "code": "idempotency_key_in_use"}}}


def test_a_request_carries_the_key_as_basic_auth_a_user_agent_and_a_json_body(api: Any) -> None:
    venti, sent = api.client({"body": {"id": "chk_1"}}, app_info={"name": "my-plugin", "version": "1.2.0"})

    api.run(venti.request("POST", "/checkouts", body={"amount": 1000}))

    request = sent[0]
    assert request.url == "https://api.ventipay.com/v1/checkouts"
    assert request.method == "POST"
    assert request.headers["authorization"] == f"Basic {base64.b64encode(b'key_test_123:').decode()}"
    assert re.fullmatch(r"ventipay-python/\d+\.\d+\.\d+\S* python/\S+ my-plugin/1\.2\.0", request.headers["user-agent"])
    assert request.headers["accept"] == "application/json"
    assert request.headers["content-type"] == "application/json"
    assert request.body == {"amount": 1000}


def test_the_query_string_spells_lists_and_nested_objects_the_way_the_api_reads_them(api: Any) -> None:
    venti, sent = api.client(
        {"body": {"object": "list", "data": [], "has_more": False}}, base_url="http://localhost:8081/v1/"
    )

    query = {
        "expand": ["customer", "payment_method"],
        "limit": 5,
        "created": {"gte": "2026-01-01"},
        "live": False,
        "nothing": None,
    }
    api.run(venti.request("GET", "/payments", query=query))

    assert sent[0].url == (
        "http://localhost:8081/v1/payments"
        "?expand%5B%5D=customer&expand%5B%5D=payment_method&limit=5&created%5Bgte%5D=2026-01-01&live=false"
    )


def test_each_object_of_a_list_keeps_its_place_in_the_query_so_two_of_them_are_not_read_as_one(api: Any) -> None:
    venti, sent = api.client({"body": {}})

    api.run(venti.request("GET", "/payments", query={"items": [{"name": "a", "tags": ["x"]}, {"name": "b"}]}))

    assert httpx.QueryParams(sent[0].search).multi_items() == [
        ("items[0][name]", "a"),
        ("items[0][tags][]", "x"),
        ("items[1][name]", "b"),
    ]


def test_the_answer_is_the_parsed_object_with_the_response_kept_beside_it_and_out_of_the_way(api: Any) -> None:
    headers = {"X-Request-Id": "req_9", "Idempotent-Replayed": "true"}
    venti, _ = api.client({"body": {"id": "cus_1"}, "headers": headers})

    customer = api.run(venti.request("GET", "/customers/cus_1"))

    assert customer == {"id": "cus_1"}
    assert isinstance(customer, dict)
    assert json.dumps(customer) == '{"id": "cus_1"}'
    assert last_response(customer).status == 200
    assert last_response(customer).request_id == "req_9"
    assert last_response(customer).idempotent_replayed is True
    assert last_response(customer).headers["x-request-id"] == "req_9"


def test_an_answer_that_is_a_list_keeps_its_response_too(api: Any) -> None:
    venti, _ = api.client({"body": [{"currency": "clp"}], "headers": {"X-Request-Id": "req_3"}})

    balance = api.run(venti.balance.retrieve())

    assert balance == [{"currency": "clp"}]
    assert last_response(balance).request_id == "req_3"
    with pytest.raises(VentiPayError, match="last_response takes what a method of the client returned"):
        last_response({"id": "cus_1"})


def test_a_success_that_is_not_json_is_an_error_not_an_object_with_nothing_in_it(api: Any) -> None:
    page = {"body": "<html>Sign in</html>", "headers": {"X-Request-Id": "req_7"}}
    venti, sent = api.client(page, {"body": '{"id":"chk_'}, {"body": ""}, {"body": '"ok"'}, page, {"status": 204})

    with pytest.raises(VentiPayUnknownError, match=r"answered 200 with a body that is not JSON$") as caught:
        api.run(venti.request("GET", "/checkouts/chk_1"))
    assert caught.value.status == 200
    assert caught.value.request_id == "req_7"

    for _ in range(3):
        with pytest.raises(VentiPayUnknownError):
            api.run(venti.request("GET", "/checkouts/chk_1"))
    # A write may have run, and is not sent again to find out.
    with pytest.raises(VentiPayUnknownError, match="may have been carried out"):
        api.run(venti.request("POST", "/checkouts", body={}))
    assert len(sent) == 5

    # No content is an answer: there is nothing to parse, and the response is still kept.
    nothing = api.run(venti.request("DELETE", "/things/th_1"))
    assert nothing == {}
    assert last_response(nothing).status == 204


def test_a_write_is_sent_with_an_idempotency_key_the_same_one_on_every_attempt_and_a_read_has_none(api: Any) -> None:
    busy = {"status": 503, "headers": RETRY_NOW}
    venti, written = api.client(busy, busy, {"body": {"id": "chk_1"}})
    api.run(venti.request("POST", "/checkouts", body={}))

    keys = [request.headers["idempotency-key"] for request in written]
    assert len(keys) == 3
    assert UUID.fullmatch(keys[0])
    assert len(set(keys)) == 1

    venti, read = api.client({"body": {"id": "chk_1"}})
    api.run(venti.request("GET", "/checkouts/chk_1"))
    assert "idempotency-key" not in read[0].headers

    venti, own = api.client({"body": {"id": "chk_1"}})
    api.run(venti.request("POST", "/checkouts", body={}, request_options={"idempotency_key": "order-1042"}))
    assert own[0].headers["idempotency-key"] == "order-1042"


def test_what_did_not_run_is_tried_again_a_gateway_error_a_dropped_connection_a_rate_limit_a_key_in_use(
    api: Any,
) -> None:
    venti, sent = api.client(
        {"status": 502, "body": "<html>Bad Gateway</html>", "headers": RETRY_NOW},
        httpx.ConnectError("connection refused"),
        {"status": 429, "body": {"error": {"type": "rate_limit_error"}}, "headers": RETRY_NOW},
        {**IN_USE, "headers": RETRY_NOW},
        {"body": {"id": "pay_1"}},
        max_retries=4,
    )

    payment = api.run(venti.request("POST", "/payments", body={}))

    assert payment["id"] == "pay_1"
    assert len(sent) == 5


@pytest.mark.parametrize(
    "answer",
    [
        {"status": 402, "body": {"error": {"type": "charge_error", "code": "insufficient_funds"}}},
        {"status": 400, "body": {"error": {"type": "invalid_request_error", "code": "invalid_amount"}}},
        {"status": 500, "body": {"error": {"type": "api_error"}}},
    ],
)
def test_an_answer_the_api_gave_is_final_a_declined_charge_a_bad_request_a_failed_write(
    api: Any, answer: dict[str, Any]
) -> None:
    venti, sent = api.client(answer)

    with pytest.raises(VentiPayError):
        api.run(venti.request("POST", "/payments/pay_1/authorize", body={}))

    assert len(sent) == 1


def test_a_read_that_failed_on_the_server_is_tried_again_a_stored_failure_is_not(api: Any) -> None:
    failed = {"status": 500, "body": {"error": {"type": "api_error"}}, "headers": RETRY_NOW}
    venti, read = api.client(failed, {"body": {"id": "pay_1"}})
    api.run(venti.request("GET", "/payments/pay_1"))
    assert len(read) == 2

    venti, replayed = api.client({**failed, "headers": {**RETRY_NOW, "Idempotent-Replayed": "true"}})
    with pytest.raises(VentiPayUnknownError):
        api.run(venti.request("GET", "/payments/pay_1"))
    assert len(replayed) == 1


def test_retries_stop_at_max_retries_and_a_write_that_is_never_retried_still_carries_its_key(api: Any) -> None:
    busy = {"status": 503, "headers": RETRY_NOW}
    venti, exhausted = api.client(busy, busy, max_retries=1)
    with pytest.raises(VentiPayUnknownError):
        api.run(venti.request("GET", "/balance"))
    assert len(exhausted) == 2

    venti, once = api.client(busy, max_retries=0)
    with pytest.raises(VentiPayUnknownError):
        api.run(venti.request("POST", "/checkouts", body={}))
    assert len(once) == 1
    assert UUID.fullmatch(once[0].headers["idempotency-key"])

    # The retries of one request are its own, whatever the client's.
    venti, overridden = api.client(busy, busy, busy, max_retries=0)
    with pytest.raises(VentiPayUnknownError):
        api.run(venti.request("GET", "/balance", request_options={"max_retries": 2}))
    assert len(overridden) == 3


def test_each_retry_waits_twice_as_long_as_the_one_before_up_to_a_ceiling_and_never_all_of_it(
    api: Any, waits: list[float]
) -> None:
    venti, _ = api.client(*[{"status": 503}] * 6, {"body": {}}, max_retries=6, timeout=0)

    api.run(venti.request("GET", "/balance"))

    # Half of 0.5, 1, 2, 4, 8 and 8 seconds: the jitter takes up to half away.
    assert waits == [0.25, 0.5, 1, 2, 4, 4]


def test_the_jitter_never_makes_a_wait_longer_than_its_backoff(api: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: list[float] = []

    async def record(seconds: float) -> None:
        recorded.append(seconds)

    monkeypatch.setattr(_client, "_sleep", recorded.append)
    monkeypatch.setattr(_client, "_async_sleep", record)
    monkeypatch.setattr(_client, "_jitter", lambda: 0.999)
    venti, _ = api.client({"status": 503}, {"body": {}})

    api.run(venti.request("GET", "/balance"))

    assert 0.49 < recorded[0] <= 0.5


def test_the_wait_the_api_asks_for_is_the_one_kept_up_to_a_minute(api: Any, waits: list[float]) -> None:
    venti, _ = api.client(
        {"status": 429, "headers": {"retry-after": "3"}},
        {"status": 503, "headers": {"retry-after": "3600"}},
        {"body": {}},
    )

    api.run(venti.request("GET", "/balance"))

    assert waits == [3, 60]


def test_a_wait_the_api_did_not_write_as_seconds_is_not_followed(api: Any, waits: list[float]) -> None:
    venti, _ = api.client(
        {"status": 503, "headers": {"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"}},
        {"status": 503, "headers": {"retry-after": "-5"}},
        {"body": {}},
    )

    api.run(venti.request("GET", "/balance"))

    assert waits == [0.25, 0.5]


def test_a_key_still_in_use_is_not_asked_about_again_before_two_seconds(api: Any, waits: list[float]) -> None:
    venti, _ = api.client(IN_USE, {"body": {}})

    api.run(venti.request("POST", "/payments", body={}))

    assert waits == [2]


def test_a_header_of_the_caller_replaces_the_one_the_client_sends_however_its_name_is_written(api: Any) -> None:
    venti, sent = api.client({"body": {}})

    options = {"headers": {"accept": "application/problem+json", "X-Trace": "abc"}}
    api.run(venti.request("GET", "/balance", request_options=options))

    assert sent[0].headers["accept"] == "application/problem+json"
    assert sent[0].headers["x-trace"] == "abc"


def test_an_idempotency_key_or_a_content_type_the_caller_wrote_as_a_header_is_the_one_sent(api: Any) -> None:
    venti, sent = api.client({"status": 503, "headers": RETRY_NOW}, {"body": {}}, {"body": {}})

    headers = {"idempotency-key": "pedido-1042", "content-type": "application/json; charset=utf-8"}
    api.run(venti.request("POST", "/checkouts", body={}, request_options={"headers": headers}))
    assert [request.headers["idempotency-key"] for request in sent] == ["pedido-1042", "pedido-1042"]
    assert sent[0].headers["content-type"] == "application/json; charset=utf-8"

    # The option is the documented way, and wins when both are given.
    options = {"idempotency_key": "pedido-1043", "headers": {"Idempotency-Key": "pedido-1042"}}
    api.run(venti.request("POST", "/checkouts", body={}, request_options=options))
    assert sent[2].headers["idempotency-key"] == "pedido-1043"

    options = {"headers": {"Idempotency-Key": "k" * 256}}
    with pytest.raises(VentiPayError, match="at most 255"):
        api.run(venti.request("POST", "/checkouts", body={}, request_options=options))


def test_an_error_carries_what_the_api_said_and_which_request_it_was(api: Any) -> None:
    error = {
        "type": "invalid_request_error",
        "code": "invalid_amount",
        "message": "El monto no es válido.",
        "detail": "amount",
        "messages": [{"path": "amount"}],
    }
    venti, _ = api.client({"status": 400, "headers": {"x-request-id": "req_42"}, "body": {"error": error}})

    with pytest.raises(VentiPayInvalidError) as caught:
        api.run(venti.request("POST", "/checkouts", body={}))

    assert type(caught.value).__name__ == "VentiPayInvalidError"
    assert caught.value.type == "invalid_request_error"
    assert caught.value.code == "invalid_amount"
    assert caught.value.message == "El monto no es válido."
    assert str(caught.value) == "El monto no es válido."
    assert caught.value.detail == "amount"
    assert caught.value.messages == [{"path": "amount"}]
    assert caught.value.status == 400
    assert caught.value.request_id == "req_42"
    assert caught.value.headers["x-request-id"] == "req_42"


@pytest.mark.parametrize(
    ("status", "body", "error_class"),
    [
        (401, {"error": {"type": "authentication_error"}}, VentiPayAuthError),
        (402, {"error": {"type": "request_error"}}, VentiPayRequestError),
        (402, {"error": {"type": "charge_error"}}, VentiPayChargeError),
        (409, {"error": {"type": "idempotency_error", "code": "something_else"}}, VentiPayIdempotencyError),
        (429, {"error": {"type": "rate_limit_error"}}, VentiPayRateLimitError),
        (500, {"error": {"type": "api_error"}}, VentiPayUnknownError),
        (403, "<html>Forbidden</html>", VentiPayAuthError),
        (404, None, VentiPayNotFoundError),
        (404, {"error": {"type": "invalid_request_error", "code": "not_found"}}, VentiPayNotFoundError),
        (400, {"error": {"type": "invalid_request_error", "code": "not_found_elsewhere"}}, VentiPayInvalidError),
        (504, "Gateway Timeout", VentiPayUnknownError),
        # A type the library does not know gets its class by status.
        (400, {"error": {"type": "__class__"}}, VentiPayInvalidError),
        # An error that is not written the way the API writes one is read for what it has.
        (422, {"error": "nope"}, VentiPayInvalidError),
        (400, {"error": {"type": 7, "code": ["x"], "message": {"es": "no"}}}, VentiPayInvalidError),
        (301, None, VentiPayUnknownError),
    ],
)
def test_each_error_type_has_its_class_and_a_body_that_is_not_the_apis_still_gets_one_by_status(
    api: Any, status: int, body: Any, error_class: type[VentiPayError]
) -> None:
    venti, _ = api.client({"status": status, "body": body}, max_retries=0)

    with pytest.raises(error_class) as caught:
        api.run(venti.request("GET", "/x"))

    assert type(caught.value) is error_class
    assert caught.value.status == status
    assert isinstance(caught.value.message, str)


def test_an_attempt_that_takes_too_long_is_a_timeout_a_kind_of_lost_connection(api: Any) -> None:
    cause = httpx.ReadTimeout("timed out")
    venti, sent = api.client(cause, timeout=0.02, max_retries=0)

    with pytest.raises(VentiPayTimeoutError, match=r"0\.02 s") as caught:
        api.run(venti.request("GET", "/balance"))

    assert isinstance(caught.value, VentiPayConnectionError)
    assert caught.value.__cause__ is cause
    assert sent[0].timeout == {"connect": 0.02, "read": 0.02, "write": 0.02, "pool": 0.02}


def test_a_connection_that_keeps_failing_ends_as_a_connection_error_with_its_cause(api: Any) -> None:
    cause = httpx.ConnectError("connection refused")
    venti, sent = api.client(cause, max_retries=0)

    with pytest.raises(VentiPayConnectionError) as caught:
        api.run(venti.request("GET", "/balance"))

    assert not isinstance(caught.value, VentiPayTimeoutError)
    assert caught.value.__cause__ is cause
    assert len(sent) == 1


def test_a_failure_that_is_not_the_networks_is_not_taken_for_one(api: Any) -> None:
    venti, sent = api.client(RuntimeError("a bug in a transport"))

    with pytest.raises(RuntimeError, match="a bug in a transport"):
        api.run(venti.request("GET", "/balance"))

    assert len(sent) == 1


def test_an_api_key_is_required() -> None:
    for client_class in (VentiPay, AsyncVentiPay):
        with pytest.raises(VentiPayError, match="API key is required"):
            client_class("")
        with pytest.raises(VentiPayError, match="API key is required"):
            client_class("   ")
        with pytest.raises(VentiPayError, match="API key is required"):
            client_class(None)  # type: ignore[arg-type]


def test_the_error_names_are_the_ones_the_node_library_uses() -> None:
    names = sorted(name for name in ventipay.__all__ if name.endswith("Error"))

    assert names == [
        "VentiPayAuthError",
        "VentiPayChargeError",
        "VentiPayConnectionError",
        "VentiPayError",
        "VentiPayIdempotencyError",
        "VentiPayInvalidError",
        "VentiPayNotFoundError",
        "VentiPayRateLimitError",
        "VentiPayRequestError",
        "VentiPaySignatureVerificationError",
        "VentiPayTimeoutError",
        "VentiPayUnknownError",
    ]
    assert issubclass(VentiPayNotFoundError, VentiPayInvalidError)
    assert issubclass(VentiPayTimeoutError, VentiPayConnectionError)
    assert all(issubclass(getattr(ventipay, name), VentiPayError) for name in names)
    assert str(VentiPayError()) == "An error occurred while communicating with the Venti API"


def test_the_server_is_the_one_asked_for_and_something_that_is_not_one_is_refused() -> None:
    assert VentiPay("key_test").base_url == "https://api.ventipay.com/v1"
    assert VentiPay("key_test", base_url="http://localhost:9000/v1").base_url == "http://localhost:9000/v1"
    assert VentiPay("key_test", base_url="http://localhost:9000/v1//").base_url == "http://localhost:9000/v1"
    for base_url in ("localhost:8081", "not a url", "ftp://api.ventipay.com", "https://", "", None):
        with pytest.raises(VentiPayError, match="base_url"):
            VentiPay("key_test", base_url=base_url)  # type: ignore[arg-type]


def test_a_date_in_the_query_is_sent_as_iso_8601_and_a_value_that_cannot_be_sent_is_refused_not_dropped(
    api: Any,
) -> None:
    venti, sent = api.client(*[{"body": {"object": "list", "data": [], "has_more": False}}] * 3)

    created = {"gte": datetime(2026, 1, 1, tzinfo=timezone.utc)}
    api.run(venti.request("GET", "/payments", query={"created": created, "limit": 5}))
    assert sent[0].search == "created%5Bgte%5D=2026-01-01T00%3A00%3A00.000Z&limit=5"

    # An instant is the same one whatever zone it was written in, and a day is only a day.
    santiago = datetime(2025, 12, 31, 21, 0, 0, 250_000, tzinfo=timezone(timedelta(hours=-3)))
    api.run(venti.request("GET", "/payments", query={"created": {"gte": santiago, "lt": date(2026, 2, 1)}}))
    assert sent[1].search == "created%5Bgte%5D=2026-01-01T00%3A00%3A00.250Z&created%5Blt%5D=2026-02-01"

    api.run(venti.request("GET", "/payments", query={"amount": 1500.0, "rate": 0.5, "tags": ("a", "b")}))
    assert sent[2].search == "amount=1500&rate=0.5&tags%5B%5D=a&tags%5B%5D=b"

    refused: list[tuple[dict[str, Any], str]] = [
        ({"created": {1, 2}}, '"created" must be'),
        ({"status": lambda: "paid"}, '"status" must be'),
        ({"amount": math.nan}, '"amount" must be'),
        ({"created": {1: "x"}}, '"created" must be'),
        ({"created": {"gte": datetime(2026, 1, 1)}}, "without a time zone"),
    ]
    for query, message in refused:
        with pytest.raises(VentiPayError, match=message):
            api.run(venti.request("GET", "/payments", query=query))
    assert len(sent) == 3


def test_a_body_is_sent_as_json_with_its_dates_and_one_that_cannot_be_is_refused(api: Any) -> None:
    venti, sent = api.client({"body": {}})

    body = {"note": "Café ñandú", "cancel_at": date(2027, 1, 31), "at": datetime(2027, 1, 31, tzinfo=timezone.utc)}
    api.run(venti.request("POST", "/subscriptions/sub_1/end", body=body))

    assert sent[0].body == {"note": "Café ñandú", "cancel_at": "2027-01-31", "at": "2027-01-31T00:00:00.000Z"}

    for value in (math.nan, {1, 2}, object(), datetime(2027, 1, 31)):
        with pytest.raises(VentiPayError):
            api.run(venti.request("POST", "/checkouts", body={"value": value}))
    assert len(sent) == 1


def test_a_write_that_timed_out_and_then_only_finds_its_key_in_use_reports_the_timeout(api: Any) -> None:
    in_use = {**IN_USE, "headers": RETRY_NOW}
    venti, sent = api.client(httpx.ReadTimeout("timed out"), in_use, in_use, timeout=0.02)

    # The timeout is what happened; the 409 only says the first attempt is still running.
    with pytest.raises(VentiPayTimeoutError):
        api.run(venti.request("POST", "/payments/pay_1/authorize", body={}))
    assert len(sent) == 3

    # Without a lost attempt before it, a key in use is reported as itself.
    venti, _ = api.client(in_use, in_use, in_use)
    with pytest.raises(VentiPayIdempotencyError):
        api.run(venti.request("POST", "/payments", body={}))


def test_a_stored_answer_is_never_asked_for_again_whatever_its_status(api: Any) -> None:
    venti, sent = api.client({"status": 503, "headers": {**RETRY_NOW, "Idempotent-Replayed": "true"}})

    with pytest.raises(VentiPayUnknownError):
        api.run(venti.request("POST", "/checkouts", body={}))

    assert len(sent) == 1


def test_a_mistake_in_the_call_is_reported_as_one_at_once_and_not_retried_as_a_network_failure(api: Any) -> None:
    venti, sent = api.client()

    mistakes: list[tuple[dict[str, Any], str]] = [
        ({"body": {}, "request_options": {"idempotency_key": "pedido-€1042"}}, "idempotency_key must be"),
        ({"body": {}, "request_options": {"idempotency_key": "k" * 256}}, "at most 255"),
        ({"body": {}, "request_options": {"idempotency_key": 1042}}, "idempotency_key must be"),
        ({"body": {}, "request_options": {"headers": {"X-Note": "ñandú"}}}, 'The header "X-Note" must be'),
        ({"body": {}, "data": {"a": "b"}}, "a JSON body or a form, not both"),
    ]
    for arguments, message in mistakes:
        with pytest.raises(VentiPayError, match=message):
            api.run(venti.request("POST", "/checkouts", **arguments))

    for timeout in (math.nan, math.inf, -1, "5", True):
        with pytest.raises(VentiPayError, match="timeout must be"):
            api.run(venti.request("GET", "/balance", request_options={"timeout": timeout}))
        with pytest.raises(VentiPayError, match="timeout must be"):
            api.client(timeout=timeout)
    for max_retries in (math.inf, math.nan, 1.5, -1, "2", True):
        with pytest.raises(VentiPayError, match="max_retries must be"):
            api.run(venti.request("GET", "/balance", request_options={"max_retries": max_retries}))
        with pytest.raises(VentiPayError, match="max_retries must be"):
            api.client(max_retries=max_retries)
    with pytest.raises(VentiPayError, match="GET request cannot carry a body"):
        api.run(venti.request("GET", "/balance", body={"a": 1}))
    with pytest.raises(VentiPayError, match=r"app_info\.name must be"):
        api.client(app_info={"name": "plugin ñ"})
    with pytest.raises(VentiPayError, match=r"app_info\.version must be"):
        api.client(app_info={"name": "plugin", "version": "1.0\n"})

    assert len(sent) == 0


def test_a_timeout_of_0_waits_without_limit_and_the_default_is_a_minute(api: Any) -> None:
    venti, sent = api.client({"body": {"id": "pay_1"}}, timeout=0)
    assert api.run(venti.request("GET", "/payments/pay_1"))["id"] == "pay_1"
    assert sent[0].timeout == {"connect": None, "read": None, "write": None, "pool": None}

    venti, sent = api.client({"body": {}}, {"body": {}})
    api.run(venti.request("GET", "/balance"))
    api.run(venti.request("GET", "/balance", request_options={"timeout": 5}))
    assert [request.timeout["read"] for request in sent] == [60, 5]


def test_closing_the_client_closes_the_connections_it_opened_and_leaves_the_ones_it_was_given() -> None:
    with VentiPay("key_test") as venti:
        own = venti._http
        assert not own.is_closed
    assert own.is_closed

    given = httpx.Client()
    with VentiPay("key_test", http_client=given):
        pass
    assert not given.is_closed
    given.close()


def test_closing_the_asynchronous_client_closes_the_connections_it_opened_and_leaves_the_ones_it_was_given() -> None:
    async def scenario() -> None:
        async with AsyncVentiPay("key_test") as venti:
            own = venti._http
        assert own.is_closed

        given = httpx.AsyncClient()
        async with AsyncVentiPay("key_test", http_client=given):
            pass
        assert not given.is_closed
        await given.aclose()

    asyncio.run(scenario())


def test_the_key_is_not_in_what_the_client_shows_of_itself() -> None:
    venti = VentiPay("key_test_secret_value")

    assert "key_test_secret_value" not in repr(venti)
    assert "key_test_secret_value" not in repr(vars(venti))


def test_an_idempotency_key_given_empty_is_refused_not_replaced_by_one_the_caller_does_not_know(api: Any) -> None:
    venti, sent = api.client()

    for key in ("", 0, False):
        with pytest.raises(VentiPayError, match="idempotency_key must be"):
            api.run(venti.request("POST", "/checkouts", body={}, request_options={"idempotency_key": key}))
    assert len(sent) == 0


def test_an_answer_that_keeps_arriving_past_the_timeout_is_a_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [0.0]

    class Trickle(httpx.SyncByteStream):
        def __iter__(self) -> Any:
            for piece in (b'{"id":', b'"pay_1"', b"}"):
                clock[0] += 4
                yield piece

    monkeypatch.setattr(_client, "_monotonic", lambda: clock[0])
    requests: list[httpx.Request] = []

    starts_after = [0.0]

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        clock[0] += starts_after[0]
        return httpx.Response(200, stream=Trickle())

    def client(**options: Any) -> VentiPay:
        return VentiPay("key_test", http_client=httpx.Client(transport=httpx.MockTransport(handler)), **options)

    # Each piece comes well within the limit, and the whole answer does not.
    with pytest.raises(VentiPayTimeoutError, match="within 10 s"):
        client(timeout=10, max_retries=1).request("GET", "/payments/pay_1")
    assert len(requests) == 2

    assert client(timeout=60).request("GET", "/payments/pay_1") == {"id": "pay_1"}
    assert client(timeout=0).request("GET", "/payments/pay_1") == {"id": "pay_1"}

    # The wait for the answer to start counts too. It is within the limit of a wait, so the
    # attempt is given up when the next piece arrives: later than its limit, and not taken.
    starts_after[0] = 8
    with pytest.raises(VentiPayTimeoutError, match="within 10 s"):
        client(timeout=10, max_retries=0).request("GET", "/payments/pay_1")


@pytest.mark.parametrize("backend", ["asyncio", "trio"])
def test_an_attempt_of_the_asynchronous_client_is_given_up_at_the_timeout_whatever_it_is_waiting_for(
    backend: str,
) -> None:
    attempts = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        # Longer than the limit of the request, with nothing for httpx's own timeouts to notice.
        await anyio.sleep(0 if request.url.path.endswith("/fast") else 5)
        return httpx.Response(200, json={"id": "pay_1"})

    async def scenario() -> None:
        http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        venti = AsyncVentiPay("key_test", http_client=http_client, timeout=0.02, max_retries=1)
        with pytest.raises(VentiPayTimeoutError, match=r"within 0\.02 s"):
            await venti.request("GET", "/payments/pay_1")
        assert await venti.request("GET", "/payments/fast") == {"id": "pay_1"}
        await http_client.aclose()

    anyio.run(scenario, backend=backend)
    assert attempts == 3


def test_a_client_of_the_caller_keeps_its_network_and_never_takes_the_place_of_the_key_or_of_the_query() -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={})

    transport = httpx.MockTransport(handler)
    given = httpx.Client(transport=transport, auth=("user", "password"), headers={"X-Team": "pagos"}, timeout=5)

    VentiPay("key_test_123", http_client=given).request("GET", "/payments", query={"limit": 5})

    assert sent[0].headers["authorization"] == f"Basic {base64.b64encode(b'key_test_123:').decode()}"
    assert sent[0].headers["x-team"] == "pagos"
    assert sent[0].url.query == b"limit=5"
    # The timeout is the library's, which is the one its retries are counted with.
    assert sent[0].extensions["timeout"]["read"] == 60

    # Query parameters of the client's own would replace the filters and the cursor of every request.
    with pytest.raises(VentiPayError, match="http_client must not have query parameters"):
        VentiPay("key_test", http_client=httpx.Client(transport=transport, params={"tenant": "t1"}))
    with pytest.raises(VentiPayError, match="http_client must not have query parameters"):
        AsyncVentiPay("key_test", http_client=httpx.AsyncClient(transport=transport, params={"tenant": "t1"}))


def test_a_server_address_that_would_send_other_credentials_or_cannot_be_asked_is_refused() -> None:
    with pytest.raises(VentiPayError, match="must not carry a user or a password"):
        VentiPay("key_test", base_url="https://user:secret@api.ventipay.com/v1")
    for base_url in ("http://localhost:abc/v1", " https://api.ventipay.com/v1", "https://api.ventipay.com/v1\n"):
        with pytest.raises(VentiPayError, match="base_url must be an http or https URL"):
            VentiPay("key_test", base_url=base_url)


def test_a_request_that_cannot_be_written_is_a_mistake_of_the_call_not_a_failure_of_the_network(api: Any) -> None:
    venti, sent = api.client()

    with pytest.raises(VentiPayError, match="The request cannot be sent") as caught:
        api.run(venti.request("GET", "/payments", query={"ids": ["pay_" + "x" * 40] * 2000}))

    assert type(caught.value) is VentiPayError
    assert len(sent) == 0


def test_a_number_that_is_an_enum_goes_into_the_query_as_its_number(api: Any) -> None:
    class PageSize(enum.IntEnum):
        LARGE = 200

    venti, sent = api.client({"body": {}})

    api.run(venti.request("GET", "/payments", query={"limit": PageSize.LARGE}))

    assert sent[0].search == "limit=200"
