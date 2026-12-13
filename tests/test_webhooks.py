from __future__ import annotations

import hashlib
import hmac
import json
import math

import pytest

import ventipay
from ventipay import AsyncVentiPay, VentiPay, VentiPayError, VentiPaySignatureVerificationError, webhooks

SECRET = "whsec_test_secret"
NOW = 1_795_700_000
# What a delivery carries: the event's id, type and mode, and the object it is about.
BODY = json.dumps(
    {"id": "evt_1", "type": "checkout.paid", "live": True, "data": {"id": "chk_1", "note": "Café ñandú"}},
    ensure_ascii=False,
)


def sign(body: str, secret: str = SECRET, timestamp: int = NOW) -> str:
    """Signed the way the API does it: HMAC-SHA256 of "<t>.<body>", hex."""
    digest = hmac.new(secret.encode(), f"{timestamp}.{body}".encode(), hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def test_a_delivery_signed_with_the_endpoint_secret_gives_its_event() -> None:
    event = webhooks.construct_event(BODY, sign(BODY), SECRET, now=NOW)

    assert event["id"] == "evt_1"
    assert event["type"] == "checkout.paid"
    assert event["live"] is True
    assert event["data"] == {"id": "chk_1", "note": "Café ñandú"}


def test_the_raw_body_may_arrive_as_bytes_and_the_header_as_a_one_item_list() -> None:
    for payload in (BODY.encode(), bytearray(BODY.encode()), memoryview(BODY.encode())):
        assert webhooks.construct_event(payload, [sign(BODY)], SECRET, now=NOW)["id"] == "evt_1"


def test_a_changed_body_another_secret_or_a_made_up_signature_is_refused() -> None:
    refused = [
        (BODY.replace("chk_1", "chk_2"), sign(BODY), SECRET),
        (BODY, sign(BODY, "whsec_other"), SECRET),
        (BODY, sign(BODY), "whsec_other"),
        (BODY, f"t={NOW},v1={'0' * 64}", SECRET),
        (BODY, f"t={NOW},v1=not-hex", SECRET),
        (BODY, f"t={NOW},v1=ñ", SECRET),
        # The same signature under another timestamp does not verify: the timestamp is signed too.
        (BODY, sign(BODY).replace(f"t={NOW}", f"t={NOW + 1}"), SECRET),
    ]
    for payload, header, secret in refused:
        with pytest.raises(VentiPaySignatureVerificationError):
            webhooks.construct_event(payload, header, secret, now=NOW)


def test_a_delivery_older_than_the_tolerance_is_refused_unless_the_check_is_turned_off() -> None:
    header = sign(BODY, SECRET, NOW - 301)

    with pytest.raises(VentiPaySignatureVerificationError, match="older than the tolerance"):
        webhooks.verify_signature(BODY, header, SECRET, now=NOW)
    webhooks.verify_signature(BODY, header, SECRET, now=NOW, tolerance=600)
    webhooks.verify_signature(BODY, header, SECRET, now=NOW, tolerance=0)
    webhooks.verify_signature(BODY, sign(BODY, SECRET, NOW - 299), SECRET, now=NOW)
    # Without a time given, the clock is the one read.
    webhooks.verify_signature(BODY, webhooks.generate_test_header(BODY, SECRET), SECRET)
    with pytest.raises(VentiPaySignatureVerificationError, match="older than the tolerance"):
        webhooks.verify_signature(BODY, sign(BODY), SECRET)


def test_only_a_tolerance_of_0_turns_the_age_check_off_a_negative_one_or_one_that_is_not_a_number_is_a_mistake() -> (
    None
):
    header = sign(BODY, SECRET, NOW - 99_999)

    for tolerance in (-1, math.nan, "300", True, None):
        with pytest.raises(VentiPayError, match="tolerance must be"):
            webhooks.verify_signature(BODY, header, SECRET, now=NOW, tolerance=tolerance)  # type: ignore[arg-type]


def test_a_missing_or_malformed_header_a_missing_secret_and_a_parsed_body_each_say_what_is_wrong() -> None:
    mistakes = [
        (BODY, None, SECRET, "header is missing"),
        (BODY, "", SECRET, "header is missing"),
        (BODY, [], SECRET, "header is missing"),
        (BODY, "v1=abc", SECRET, "malformed"),
        (BODY, f"t={NOW}", SECRET, "malformed"),
        (BODY, f"t=-{NOW},v1=abc", SECRET, "malformed"),
        (BODY, f"t=١٢٣,v1={'0' * 64}", SECRET, "malformed"),
        (BODY, sign(BODY), "", "secret is required"),
        (BODY, sign(BODY), None, "secret is required"),
        (json.loads(BODY), sign(BODY), SECRET, "raw request body"),
    ]
    for payload, header, secret, message in mistakes:
        with pytest.raises(VentiPaySignatureVerificationError, match=message):
            webhooks.verify_signature(payload, header, secret, now=NOW)


def test_any_of_several_signatures_in_the_header_may_match_as_during_a_secret_rotation() -> None:
    timestamp, current = sign(BODY).split(",")

    webhooks.verify_signature(BODY, f"{timestamp},v1={'a' * 64},{current}", SECRET, now=NOW)
    webhooks.verify_signature(BODY, f" {timestamp} , v1={'a' * 64} , {current} ", SECRET, now=NOW)


def test_generate_test_header_signs_the_way_venti_does_and_the_clients_expose_the_same_helpers() -> None:
    assert webhooks.generate_test_header(BODY, SECRET, NOW) == sign(BODY)
    assert webhooks.generate_test_header(BODY.encode(), SECRET, NOW) == sign(BODY)

    for venti in (VentiPay("key_test"), AsyncVentiPay("key_test")):
        header = venti.webhooks.generate_test_header(BODY, SECRET)
        assert venti.webhooks.construct_event(BODY, header, SECRET)["id"] == "evt_1"
        venti.webhooks.verify_signature(BODY, header, SECRET)
    assert ventipay.webhooks is webhooks


def test_a_body_that_is_not_valid_text_is_refused_like_any_other_that_was_not_signed() -> None:
    with pytest.raises(VentiPaySignatureVerificationError, match="does not match"):
        webhooks.construct_event('{"note":"\udcff"}', sign(BODY), SECRET, now=NOW)
