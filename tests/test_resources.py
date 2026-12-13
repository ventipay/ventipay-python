from __future__ import annotations

import inspect
import io
import json
import re
from pathlib import Path
from typing import Any

import pytest

from scripts.generate import RESERVED_PARAMETERS, RESERVED_RESOURCES, generate
from ventipay import (
    APIClient,
    AsyncAPIClient,
    AsyncPaginator,
    AsyncVentiPay,
    Page,
    RequestOptions,
    VentiPay,
    VentiPayError,
    _resources,
    webhooks,
)
from ventipay._params import REQUEST_OPTIONS

from .conftest import RETRY_NOW

ROOT = Path(__file__).parent.parent
EMPTY_LIST = {"body": {"object": "list", "data": [], "has_more": False}}

generated = generate()


def test_the_generated_files_are_what_the_generator_writes_from_the_document() -> None:
    for name, content in generated.files.items():
        on_disk = (ROOT / "src" / "ventipay" / name).read_text(encoding="utf-8")
        assert on_disk == content, f"{name} is stale: run `uv run python scripts/generate.py`"


def test_every_method_has_the_name_venti_s_other_libraries_give_it() -> None:
    # tests/fixtures/names.json holds the names of the Node.js library, in snake_case: a call reads the same
    # in both. scripts/node_names.py writes it from that library's generator.
    expected = json.loads((ROOT / "tests" / "fixtures" / "names.json").read_text(encoding="utf-8"))

    names = {operation.key: f"{operation.resource}.{operation.name}" for operation in generated.operations}

    assert names == expected


def test_every_method_asks_for_the_operation_it_is_generated_from(api: Any) -> None:
    for operation in generated.operations:
        venti, sent = api.client(EMPTY_LIST, max_retries=0)
        method = getattr(getattr(venti, operation.resource), operation.name)

        api.run(method("id_1") if operation.has_id else method())

        assert sent[0].method == operation.method.upper(), operation.key
        assert sent[0].path == f"/v1{operation.route.replace('{id}', 'id_1')}", operation.key
        assert sent[0].search == "", operation.key
        assert sent[0].content == b"", operation.key


def test_both_clients_have_the_same_resources_and_methods_and_only_a_list_is_not_awaited() -> None:
    venti, awaited = VentiPay("key_test"), AsyncVentiPay("key_test")
    lists = {(operation.resource, operation.name) for operation in generated.operations if operation.is_list}

    for operation in generated.operations:
        method = getattr(getattr(venti, operation.resource), operation.name)
        async_method = getattr(getattr(awaited, operation.resource), operation.name)
        is_list = (operation.resource, operation.name) in lists

        assert not inspect.iscoroutinefunction(method)
        assert inspect.iscoroutinefunction(async_method) is not is_list, operation.key
        assert inspect.getdoc(method) == inspect.getdoc(async_method)
        assert f"`{operation.key}`" in (inspect.getdoc(method) or "")


def test_a_read_sends_its_parameters_in_the_query_string(api: Any) -> None:
    venti, sent = api.client({"body": {"id": "chk_1", "object": "checkout"}})

    checkout = api.run(venti.checkouts.retrieve("chk_1", expand=["customer"]))

    assert checkout["id"] == "chk_1"
    assert sent[0].method == "GET"
    assert sent[0].url == "https://api.ventipay.com/v1/checkouts/chk_1?expand%5B%5D=customer"
    assert sent[0].content == b""


def test_a_create_sends_its_parameters_as_the_body(api: Any) -> None:
    venti, sent = api.client({"body": {"id": "chk_1", "object": "checkout"}})
    params: Any = {"currency": "clp", "items": [{"name": "Pedido #1042", "unit_price": 19990, "quantity": 1}]}

    api.run(venti.checkouts.create(**params, request_options={"idempotency_key": "pedido-1042"}))

    assert sent[0].method == "POST"
    assert sent[0].url == "https://api.ventipay.com/v1/checkouts"
    assert sent[0].body == params
    assert sent[0].headers["idempotency-key"] == "pedido-1042"


def test_a_write_puts_what_the_api_reads_from_the_query_there_and_the_rest_in_the_body(api: Any) -> None:
    venti, sent = api.client(
        {"body": {"id": "inv_1", "object": "invoice"}}, {"body": {"id": "sub_1", "object": "subscription"}}
    )

    api.run(venti.invoices.authorize("inv_1", payment_method_id="pm_1", expand=["customer"]))
    assert sent[0].url == "https://api.ventipay.com/v1/invoices/inv_1/authorize?expand%5B%5D=customer"
    assert sent[0].body == {"payment_method_id": "pm_1"}

    api.run(venti.subscriptions.suspend("sub_1", expand=["customer"]))
    assert sent[1].url == "https://api.ventipay.com/v1/subscriptions/sub_1/suspend?expand%5B%5D=customer"
    assert sent[1].content == b""
    assert "content-type" not in sent[1].headers


def test_a_parameter_the_reference_does_not_name_is_still_sent_where_the_rest_of_them_go(api: Any) -> None:
    venti, sent = api.client({"body": {"id": "sub_1"}}, {"body": {"id": "cus_1"}})

    api.run(venti.subscriptions.suspend("sub_1", expand=["customer"], reason="fraud"))
    assert sent[0].url == "https://api.ventipay.com/v1/subscriptions/sub_1/suspend?expand%5B%5D=customer"
    assert sent[0].body == {"reason": "fraud"}

    api.run(venti.customers.retrieve("cus_1", fields="id"))
    assert sent[1].search == "fields=id"


def test_a_delete_sends_in_the_body_what_the_api_reads_from_the_body(api: Any) -> None:
    venti, sent = api.client(
        {"body": {"id": "sub_1", "object": "subscription"}}, {"body": {"id": "wh_1", "object": "webhook"}}
    )

    api.run(venti.subscriptions.cancel("sub_1", cancel_at="2027-01-31", expand=["customer"]))
    assert sent[0].method == "DELETE"
    assert sent[0].url == "https://api.ventipay.com/v1/subscriptions/sub_1?expand%5B%5D=customer"
    assert sent[0].body == {"cancel_at": "2027-01-31"}

    api.run(venti.webhooks.delete("wh_1"))
    assert sent[1].method == "DELETE"
    assert sent[1].url == "https://api.ventipay.com/v1/webhooks/wh_1"
    assert sent[1].content == b""


def test_a_none_the_api_gives_a_meaning_to_is_sent_not_left_out_it_reverts_a_scheduled_cancellation(api: Any) -> None:
    venti, sent = api.client({"body": {"id": "sub_1", "object": "subscription"}})

    api.run(venti.subscriptions.cancel("sub_1", cancel_at=None))

    assert sent[0].body == {"cancel_at": None}


def test_a_parameter_whose_name_is_not_one_in_python_is_passed_by_its_name_in_the_api(api: Any) -> None:
    venti, sent = api.client(EMPTY_LIST)

    api.run(venti.balance_transactions.list(**{"-type": "payout"}, limit=5))

    assert sent[0].search == "-type=payout&limit=5"


def test_an_upload_goes_as_a_form_with_its_files_and_is_sent_whole_again_on_a_retry(api: Any, tmp_path: Path) -> None:
    on_disk = tmp_path / "boleta.pdf"
    on_disk.write_bytes(b"%PDF-1.7 on disk")
    venti, sent = api.client({"status": 503, "headers": RETRY_NOW}, {"body": {"object": "dispute"}})

    with on_disk.open("rb") as opened:
        files = [
            b"%PDF-1.7 bytes",
            ("guia.pdf", io.BytesIO(b"%PDF-1.7 named"), "application/pdf"),
            ("correo.txt", b"Hola"),
            on_disk,
            opened,
        ]
        api.run(venti.disputes.upload_evidence("dp_1", files=files))

    first, second = sent
    assert first.url == "https://api.ventipay.com/v1/disputes/dp_1/upload"
    assert re.fullmatch(r"multipart/form-data; boundary=\S+", first.headers["content-type"])
    assert re.fullmatch(r"[0-9a-f-]{36}", first.headers["idempotency-key"])
    assert second.headers["idempotency-key"] == first.headers["idempotency-key"]
    parts = re.findall(rb'name="files"; filename="([^"]+)"\r\nContent-Type: (\S+)\r\n\r\n(.*?)\r\n--', first.content)
    assert parts == [
        (b"upload", b"application/octet-stream", b"%PDF-1.7 bytes"),
        (b"guia.pdf", b"application/pdf", b"%PDF-1.7 named"),
        (b"correo.txt", b"application/octet-stream", b"Hola"),
        (b"boleta.pdf", b"application/octet-stream", b"%PDF-1.7 on disk"),
        (b"boleta.pdf", b"application/octet-stream", b"%PDF-1.7 on disk"),
    ]
    # A file is read once, so what the second attempt sends is what the first did.
    boundary = first.headers["content-type"].partition("boundary=")[2].encode()
    again = second.headers["content-type"].partition("boundary=")[2].encode()
    assert second.content.replace(again, boundary) == first.content


def test_a_file_that_is_not_one_is_refused_before_any_request(api: Any) -> None:
    venti, sent = api.client()

    mistakes: list[tuple[Any, str]] = [
        ("boleta.pdf", "must be bytes, a file opened in binary mode, a path"),
        (io.StringIO("texto"), "must be bytes, a file opened in binary mode, a path"),
        (("boleta.pdf",), r"as a tuple is \(filename, content\)"),
        ((b"%PDF", "boleta.pdf"), r"as a tuple is \(filename, content\)"),
        (("boleta.pdf", b"%PDF", 7), r"as a tuple is \(filename, content\)"),
    ]
    for file, message in mistakes:
        with pytest.raises(VentiPayError, match=message):
            api.run(venti.disputes.upload_evidence("dp_1", files=[file]))
    with pytest.raises(VentiPayError, match='"note" must be a string to go in a form'):
        api.run(venti.disputes.upload_evidence("dp_1", files=[b"%PDF"], note=7))
    assert len(sent) == 0


def test_a_list_is_a_page_to_read_and_every_item_to_iterate(api: Any) -> None:
    def page(ids: list[str], more: bool) -> dict[str, Any]:
        return {"body": {"object": "list", "data": [{"id": id} for id in ids], "has_more": more}}

    venti, sent = api.client(page(["cus_1", "cus_2"], True), page(["cus_3"], False))

    customers = venti.customers.list(limit=2)

    assert isinstance(customers, Page if api.kind == "sync" else AsyncPaginator)
    assert len(api.run(customers).data) == 2
    assert [customer["id"] for customer in api.items(customers)] == ["cus_1", "cus_2", "cus_3"]
    assert len(sent) == 2


def test_an_id_is_escaped_before_it_goes_into_the_path(api: Any) -> None:
    venti, sent = api.client({"body": {}}, {"body": {}})

    api.run(venti.payments.retrieve("pay_1/../../customers"))
    api.run(venti.payments.retrieve("pay_1?expand[]=customer#ñ"))

    assert sent[0].path == "/v1/payments/pay_1%2F..%2F..%2Fcustomers"
    assert sent[1].path == "/v1/payments/pay_1%3Fexpand%5B%5D%3Dcustomer%23%C3%B1"
    assert sent[1].search == ""


def test_an_id_that_would_ask_for_something_else_is_refused_before_any_request(api: Any) -> None:
    venti, sent = api.client()

    # Empty, the path is the list's. A dot or two are resolved away by the URL, to the list or to another resource.
    with pytest.raises(VentiPayError, match="An id is required"):
        api.run(venti.checkouts.retrieve(""))
    with pytest.raises(VentiPayError, match="An id is required"):
        api.run(venti.checkouts.cancel(None))
    with pytest.raises(VentiPayError, match=r'"\." is not an id'):
        api.run(venti.checkouts.retrieve("."))
    with pytest.raises(VentiPayError, match=r'"\.\." is not an id'):
        api.run(venti.payments.refund("..", amount=5000))
    with pytest.raises(VentiPayError, match=r'"\.\." is not an id'):
        api.run(venti.customers.list_payment_methods(".."))
    with pytest.raises(VentiPayError, match="An id is required"):
        api.run(venti.customers.list_payment_methods("").to_list(limit=5))
    with pytest.raises(TypeError):
        api.run(venti.checkouts.retrieve())
    assert len(sent) == 0


def test_the_options_of_a_request_are_a_keyword_of_every_method_and_never_a_parameter_of_the_api(api: Any) -> None:
    venti, sent = api.client({"body": {}}, {"body": {}}, EMPTY_LIST)

    api.run(venti.customers.retrieve("cus_1", request_options={"headers": {"X-Test": "a"}}))
    api.run(venti.customers.update("cus_1", name="Ana", request_options={"headers": {"X-Test": "b"}}))
    api.run(venti.customers.list(request_options={"headers": {"X-Test": "c"}}))

    assert [request.headers["x-test"] for request in sent] == ["a", "b", "c"]
    assert sent[0].search == ""
    assert sent[1].body == {"name": "Ana"}
    assert sent[2].search == ""


def test_the_webhooks_resource_and_the_webhook_helpers_live_on_the_same_property(api: Any) -> None:
    venti, sent = api.client(EMPTY_LIST)

    api.run(venti.webhooks.list())
    assert sent[0].path == "/v1/webhooks"

    body = json.dumps({"id": "evt_1", "type": "checkout.paid", "live": False, "data": {}})
    event = venti.webhooks.construct_event(body, webhooks.generate_test_header(body, "whsec_test"), "whsec_test")
    assert event["id"] == "evt_1"


def test_no_operation_of_the_webhooks_resource_takes_the_name_of_a_helper_it_shares_the_property_with() -> None:
    helpers = ("construct_event", "verify_signature", "generate_test_header")

    clashes = [helper for helper in helpers if hasattr(_resources.Webhooks, helper)]

    assert clashes == [], "name the operation in OVERRIDES of scripts/generate.py"


def test_a_metadata_filter_goes_into_the_query_string_the_way_the_api_reads_it(api: Any) -> None:
    venti, sent = api.client(EMPTY_LIST)

    api.run(venti.invoices.list(metadata={"order_id": "1042"}))

    assert sent[0].url == "https://api.ventipay.com/v1/invoices?metadata%5Border_id%5D=1042"


def test_a_resource_is_made_once_and_belongs_to_its_client() -> None:
    venti, other = VentiPay("key_test"), VentiPay("key_test")

    assert venti.checkouts is venti.checkouts
    assert venti.checkouts is not other.checkouts


def test_an_option_of_the_request_given_as_a_parameter_is_refused_not_sent_to_the_api(api: Any) -> None:
    venti, sent = api.client()

    calls: list[tuple[Any, tuple[Any, ...], dict[str, Any]]] = [
        (venti.checkouts.create, (), {"currency": "clp", "idempotency_key": "pedido-1042"}),
        (venti.checkouts.retrieve, ("chk_1",), {"timeout": 5}),
        (venti.customers.retrieve, ("cus_1",), {"max_retries": 0}),
        (venti.invoices.authorize, ("inv_1",), {"payment_method_id": "pm_1", "idempotency_key": "pedido-1042"}),
        (venti.customers.list, (), {"headers": {"X-Trace": "abc"}}),
        (venti.disputes.upload_evidence, ("dp_1",), {"files": [b"%PDF"], "idempotency_key": "pedido-1042"}),
    ]
    for method, arguments, params in calls:
        option = next(name for name in params if name in REQUEST_OPTIONS)
        with pytest.raises(VentiPayError, match=f'{option} is an option of the request.*request_options={{"{option}"'):
            api.run(method(*arguments, **params))
    assert len(sent) == 0


def test_the_options_refused_as_parameters_are_the_ones_a_request_takes_and_the_api_names_no_parameter_like_them() -> (
    None
):
    assert sorted(REQUEST_OPTIONS) == sorted(RequestOptions.__annotations__)
    assert set(REQUEST_OPTIONS) <= set(RESERVED_PARAMETERS)

    # And no resource takes the name of something the client has of its own.
    venti = VentiPay("key_test")
    own = {name for client in (APIClient, AsyncAPIClient) for name in dir(client)} | set(vars(venti))
    assert {name for name in own if not name.startswith("_")} == set(RESERVED_RESOURCES)
