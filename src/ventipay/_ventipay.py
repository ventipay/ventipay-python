from __future__ import annotations

from functools import cached_property

from . import _resources, webhooks


class Webhooks(_resources.Webhooks):
    """The webhooks resource of the API, plus the helpers to verify a delivery."""

    construct_event = staticmethod(webhooks.construct_event)
    verify_signature = staticmethod(webhooks.verify_signature)
    generate_test_header = staticmethod(webhooks.generate_test_header)


class AsyncWebhooks(_resources.AsyncWebhooks):
    """The webhooks resource of the API, plus the helpers to verify a delivery."""

    construct_event = staticmethod(webhooks.construct_event)
    verify_signature = staticmethod(webhooks.verify_signature)
    generate_test_header = staticmethod(webhooks.generate_test_header)


class VentiPay(_resources.Resources):
    """
    The Venti API client.

        from ventipay import VentiPay

        venti = VentiPay("key_...")
        checkout = venti.checkouts.create(currency="clp", items=[{"unit_price": 19990, "quantity": 1}])

    The resources (venti.checkouts, venti.customers, ...) and their types are
    generated from the API's OpenAPI document (scripts/generate.py).
    """

    @cached_property
    def webhooks(self) -> Webhooks:
        return Webhooks(self)


class AsyncVentiPay(_resources.AsyncResources):
    """
    The Venti API client for asyncio and trio: the same resources and methods
    as VentiPay, awaited.

        from ventipay import AsyncVentiPay

        venti = AsyncVentiPay("key_...")
        checkout = await venti.checkouts.create(currency="clp", items=[{"unit_price": 19990, "quantity": 1}])
    """

    @cached_property
    def webhooks(self) -> AsyncWebhooks:
        return AsyncWebhooks(self)
