"""
What a type checker makes of code that uses the library. This file is never
run: mypy and pyright read it, both in strict mode. Each line marked
`# type: ignore` is a mistake they must report, and they fail when it is not
one any more.
"""

from __future__ import annotations

from typing_extensions import assert_type

import ventipay
from ventipay import AsyncPage, AsyncVentiPay, LastResponse, Page, VentiPay, last_response, types


def reads(venti: VentiPay) -> None:
    checkout = venti.checkouts.retrieve("chk_1", expand=["customer"])
    assert_type(checkout, types.Checkout)
    assert_type(checkout["id"], str)
    assert_type(checkout["amount"], int)
    assert_type(checkout["items"], "list[types.CheckoutItem] | None")
    assert_type(last_response(checkout), LastResponse)
    assert_type(last_response(checkout).request_id, "str | None")

    checkout["identifier"]  # type: ignore
    venti.checkouts.retrieve()  # type: ignore
    venti.checkouts.retrieve("chk_1", expand="customer")  # type: ignore
    venti.checkouts.retrieve("chk_1", expanded=["customer"])  # type: ignore
    venti.checkouts.retrieve("chk_1", {"expand": ["customer"]})  # type: ignore

    # A method the reference gives no parameters takes none.
    assert_type(venti.customers.retrieve("cus_1"), types.Customer)
    venti.customers.retrieve("cus_1", expand=["level"])  # type: ignore

    # An answer that is not an object keeps its shape.
    assert_type(venti.balance.retrieve(), list[types.Balance])


def writes(venti: VentiPay) -> None:
    checkout = venti.checkouts.create(
        currency="clp",
        items=[{"name": "Pedido #1042", "unit_price": 19990, "quantity": 1}],
        request_options={"idempotency_key": "pedido-1042", "timeout": 10, "max_retries": 0},
    )
    assert_type(checkout, types.Checkout)

    params: types.CheckoutsCreateParams = {"currency": "clp", "items": []}
    venti.checkouts.create(**params)
    venti.checkouts.create(currency="clp")  # type: ignore

    venti.checkouts.create(currency=152)  # type: ignore
    venti.checkouts.create(currency="clp", items=[{"unit_price": "19990"}])  # type: ignore
    venti.checkouts.create(currency="clp", request_options={"idempotency": "pedido-1042"})  # type: ignore
    venti.subscriptions.cancel("sub_1", cancel_at=None)
    venti.disputes.upload_evidence(
        "dp_1", files=[b"%PDF", ("boleta.pdf", b"%PDF"), ("boleta.pdf", b"%PDF", "application/pdf")]
    )
    venti.disputes.upload_evidence("dp_1", files=["boleta.pdf"])  # type: ignore


def lists(venti: VentiPay) -> None:
    page = venti.customers.list(limit=50)
    assert_type(page, Page[types.Customer])
    assert_type(page.data, list[types.Customer])
    assert_type(page.has_more, bool)
    assert_type(page.to_list(limit=100), list[types.Customer])
    for customer in page:
        assert_type(customer, types.Customer)

    page.to_list()  # type: ignore
    venti.customers.list(limit="50")  # type: ignore


async def awaited(venti: AsyncVentiPay) -> None:
    assert_type(await venti.checkouts.retrieve("chk_1"), types.Checkout)
    assert_type(await venti.balance.retrieve(), list[types.Balance])

    page = await venti.customers.list(limit=50)
    assert_type(page, AsyncPage[types.Customer])
    assert_type(await page.to_list(limit=100), list[types.Customer])
    assert_type(await venti.customers.list().to_list(limit=100), list[types.Customer])
    async for customer in venti.customers.list():
        assert_type(customer, types.Customer)

    for _ in venti.customers.list():  # type: ignore
        pass
    venti.checkouts.retrieve("chk_1")["id"]  # type: ignore


def webhooks(venti: VentiPay, body: bytes, header: str | None) -> None:
    event = venti.webhooks.construct_event(body, header, "whsec_1", tolerance=600)
    assert_type(event, ventipay.WebhookEvent)
    assert_type(event["type"], str)
    assert_type(ventipay.webhooks.construct_event(body, header, "whsec_1"), ventipay.WebhookEvent)

    venti.webhooks.construct_event({"id": "evt_1"}, header, "whsec_1")  # type: ignore


def errors(error: ventipay.VentiPayError) -> None:
    assert_type(error.code, "str | None")
    assert_type(error.status, "int | None")
    assert_type(error.request_id, "str | None")


def clients() -> None:
    VentiPay("key_test", timeout=30, max_retries=3, app_info={"name": "my-plugin", "version": "1.2.0"})
    AsyncVentiPay("key_test", base_url="http://localhost:8081/v1")
    VentiPay()  # type: ignore
    VentiPay("key_test", retries=3)  # type: ignore
    VentiPay("key_test", app_info={"version": "1.2.0"})  # type: ignore
