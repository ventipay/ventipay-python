from __future__ import annotations

import gc
from typing import Any

import anyio
import pytest

from ventipay import AsyncPage, AsyncPaginator, Page, VentiPayAuthError, VentiPayError, VentiPayUnknownError


def page(ids: list[str], more: bool, cursor: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"object": "list", "data": [{"id": id} for id in ids], "has_more": more}
    if cursor:
        body["next_cursor"] = cursor
    return {"body": body, "headers": {"X-Request-Id": "req_1"}}


def backward(ids: list[str], previous: bool, cursor: str | None = None) -> dict[str, Any]:
    # A backward page always says has_more (there is a way forward: where the
    # caller came from); has_previous and previous_cursor are its own direction.
    body: dict[str, Any] = {
        "object": "list",
        "data": [{"id": id} for id in ids],
        "has_more": True,
        "has_previous": previous,
    }
    if cursor:
        body["previous_cursor"] = cursor
    return {"body": body}


def ids_of(items: list[Any]) -> list[str]:
    return [item["id"] for item in items]


def test_a_list_gives_its_first_page_with_the_response_it_came_in(api: Any) -> None:
    venti, sent = api.client(page(["cus_1", "cus_2"], True, "cur_a"))

    first = api.run(venti.customers.list(limit=2, expand=["level"]))

    assert isinstance(first, Page if api.kind == "sync" else AsyncPage)
    assert ids_of(first.data) == ["cus_1", "cus_2"]
    assert first.has_more is True
    assert first.next_cursor == "cur_a"
    assert first.has_previous is None
    assert first.last_response.status == 200
    assert first.last_response.request_id == "req_1"
    assert len(sent) == 1
    assert sent[0].url == "https://api.ventipay.com/v1/customers?limit=2&expand%5B%5D=level"


def test_iterating_walks_every_page_following_the_cursor_the_api_returns_and_keeping_the_filters(api: Any) -> None:
    venti, sent = api.client(
        page(["cus_1", "cus_2"], True, "cur_a"),
        page(["cus_3", "cus_4"], True, "cur_b"),
        page(["cus_5"], False),
    )

    customers = api.items(venti.customers.list(limit=2, country="cl"))

    assert ids_of(customers) == ["cus_1", "cus_2", "cus_3", "cus_4", "cus_5"]
    assert [request.search for request in sent] == [
        "limit=2&country=cl",
        "limit=2&country=cl&starting_after=cur_a",
        "limit=2&country=cl&starting_after=cur_b",
    ]


def test_a_list_started_with_ending_before_is_walked_backward_away_from_the_cursor(api: Any) -> None:
    venti, sent = api.client(
        backward(["cus_48", "cus_49"], True, "cur_48"),
        backward(["cus_46", "cus_47"], True),
        backward(["cus_45"], False),
    )

    customers = api.run(venti.customers.list(limit=2, ending_before="cus_50").to_list(limit=100))

    assert ids_of(customers) == ["cus_49", "cus_48", "cus_47", "cus_46", "cus_45"]
    assert [request.search for request in sent] == [
        "limit=2&ending_before=cus_50",
        "limit=2&ending_before=cur_48",
        "limit=2&ending_before=cus_46",
    ]


def test_without_a_cursor_the_next_page_starts_after_the_last_id(api: Any) -> None:
    venti, sent = api.client(page(["cus_1", "cus_2"], True), page(["cus_3"], False))

    assert len(api.items(venti.customers.list())) == 3
    assert sent[1].search == "starting_after=cus_2"


def test_to_list_stops_at_its_limit_and_asks_for_no_page_it_does_not_need(api: Any) -> None:
    venti, sent = api.client(page(["cus_1", "cus_2"], True, "cur_a"), page(["cus_3", "cus_4"], True, "cur_b"))

    customers = api.run(venti.customers.list(limit=2).to_list(limit=3))

    assert ids_of(customers) == ["cus_1", "cus_2", "cus_3"]
    assert len(sent) == 2


def test_to_list_asks_for_pages_as_large_as_its_limit_allows_when_the_list_has_no_page_size_of_its_own(
    api: Any,
) -> None:
    venti, sent = api.client(page(["cus_1", "cus_2"], True, "cur_a"), page(["cus_3"], False))

    api.run(venti.customers.list(country="cl").to_list(limit=1000))

    if api.kind == "sync":
        # The first page is already there when to_list is called: the ones after it are the large ones.
        assert [request.search for request in sent] == ["country=cl", "country=cl&starting_after=cur_a&limit=200"]
    else:
        assert [request.search for request in sent] == [
            "country=cl&limit=200",
            "country=cl&limit=200&starting_after=cur_a",
        ]

    venti, small = api.client(page(["cus_1"], True, "cur_a"), page(["cus_2"], False))
    api.run(venti.customers.list().to_list(limit=50))
    assert small[-1].search.split("&")[0 if api.kind == "async" else -1] == "limit=50"

    venti, own = api.client(page(["cus_1"], True, "cur_a"), page(["cus_2"], False))
    api.run(venti.customers.list(limit=5).to_list(limit=1000))
    assert [request.search for request in own] == ["limit=5", "limit=5&starting_after=cur_a"]


def test_to_list_refuses_to_run_without_a_limit(api: Any) -> None:
    for limit in (None, -1, 2.5, "10", True):
        venti, _ = api.client(page(["cus_1"], False))
        with pytest.raises(VentiPayError, match="needs a limit"):
            api.run(venti.customers.list().to_list(limit=limit))
    venti, _ = api.client(page(["cus_1"], False))
    with pytest.raises(TypeError):
        api.run(venti.customers.list().to_list())


def test_a_limit_of_0_takes_nothing(api: Any) -> None:
    venti, _ = api.client(page(["cus_1"], True))

    assert api.run(venti.customers.list().to_list(limit=0)) == []


def test_a_page_that_claims_more_but_is_empty_ends_the_walk_instead_of_looping(api: Any) -> None:
    venti, sent = api.client(page([], True))

    assert api.run(venti.customers.list().to_list(limit=10)) == []
    assert len(sent) == 1


def test_a_page_is_iterated_from_itself_on_and_a_page_asked_for_twice_is_fetched_once(api: Any) -> None:
    venti, sent = api.client(page(["cus_1", "cus_2"], True, "cur_a"), page(["cus_3"], False))

    listing = venti.customers.list(limit=2)
    first = api.run(listing)
    again = api.run(listing)
    customers = api.items(first)

    assert again is first
    assert ids_of(customers) == ["cus_1", "cus_2", "cus_3"]
    assert len(sent) == 2
    assert ids_of(api.run(first.to_list(limit=1))) == ["cus_1"]
    assert repr(first) == f"<{type(first).__name__} of 2 items, has_more=True>"


def test_a_list_of_the_asynchronous_client_is_not_asked_for_until_it_is_awaited_or_iterated(api: Any) -> None:
    if api.kind == "sync":
        pytest.skip("the synchronous client asks at once")
    venti, sent = api.client(page(["cus_1"], False))

    listing = venti.customers.list()

    assert isinstance(listing, AsyncPaginator)
    assert len(sent) == 0
    assert ids_of(api.items(listing)) == ["cus_1"]
    assert len(sent) == 1


def test_a_failed_list_fails_where_it_is_asked_for(api: Any) -> None:
    unauthorized = {"status": 401, "body": {"error": {"type": "authentication_error"}}}

    venti, _ = api.client(unauthorized)
    with pytest.raises(VentiPayAuthError):
        api.run(venti.customers.list())
    venti, _ = api.client(unauthorized)
    with pytest.raises(VentiPayAuthError):
        api.items(venti.customers.list())
    venti, _ = api.client(unauthorized)
    with pytest.raises(VentiPayAuthError):
        api.run(venti.customers.list().to_list(limit=1))

    # The second page fails where the walk reaches it, with the first already given.
    venti, sent = api.client(page(["cus_1"], True, "cur_a"), unauthorized)
    with pytest.raises(VentiPayAuthError):
        api.items(venti.customers.list())
    assert len(sent) == 2


def test_an_answer_that_is_not_a_list_is_an_error_not_an_empty_page(api: Any) -> None:
    venti, _ = api.client({"body": {"id": "cus_1"}, "headers": {"X-Request-Id": "req_5"}})

    with pytest.raises(VentiPayUnknownError, match="answered 200 to a list without its data") as caught:
        api.run(venti.customers.list())

    assert caught.value.request_id == "req_5"


def test_the_options_of_a_list_go_with_every_one_of_its_pages(api: Any) -> None:
    venti, sent = api.client(page(["cus_1"], True, "cur_a"), page(["cus_2"], False))

    api.items(venti.customers.list(request_options={"headers": {"X-Trace": "abc"}}))

    assert [request.headers["x-trace"] for request in sent] == ["abc", "abc"]


def test_a_list_under_an_object_keeps_its_id_on_every_page(api: Any) -> None:
    venti, sent = api.client(page(["pm_1"], True, "cur_a"), page(["pm_2"], False))

    api.items(venti.customers.list_payment_methods("cus_1"))

    assert [request.path for request in sent] == ["/v1/customers/cus_1/payment_methods"] * 2


def test_a_walk_left_before_its_end_leaves_nothing_behind_for_the_event_loop_to_warn_about(api: Any) -> None:
    if api.kind == "sync":
        pytest.skip("only an asynchronous walk can be left open")
    venti, sent = api.client(page(["cus_1", "cus_2"], True, "cur_a"))

    async def leave_early() -> str:
        async for customer in venti.customers.list(limit=2):
            return customer["id"]
        return ""

    assert anyio.run(leave_early, backend=api.backend) == "cus_1"
    gc.collect()
    assert len(sent) == 1
