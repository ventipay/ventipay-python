"""
Lists. The API answers one page at a time:
`{ "object": "list", "data": [...], "has_more": ..., "next_cursor": ... }`, at most 200 items a page.

A list call returns its first page, which is also an iterator over every item,
fetching the following pages as it goes:

    page = venti.customers.list(limit=50)
    for customer in venti.customers.list(): ...
    customers = venti.customers.list().to_list(limit=1000)

With the asynchronous client the call is awaited for its first page, or
iterated with `async for` without awaiting it first.

A list started with `ending_before` is walked the other way: towards the start
of the list, each page from its last item to its first, so the items keep
coming in one continuous order away from the cursor.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Generator, Iterator, Mapping
from typing import TYPE_CHECKING, Any, Generic, TypeVar, cast

from ._client import LastResponse, RequestOptions, last_response
from ._errors import VentiPayError, VentiPayUnknownError
from ._json import as_dict, as_list
from ._params import path as path_of

if TYPE_CHECKING:
    from ._client import APIClient, AsyncAPIClient

T = TypeVar("T")

MAX_PAGE_SIZE = 200


def _is_backward(query: Mapping[str, object]) -> bool:
    return query.get("ending_before") is not None and query.get("starting_after") is None


def _id_of(item: object) -> str | None:
    found = (as_dict(item) or {}).get("id")
    return found if isinstance(found, str) else None


def _check_limit(limit: object) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        raise VentiPayError("to_list needs a limit: to_list(limit=1000)")
    return limit


def _page_size(query: Mapping[str, object], limit: int) -> dict[str, object]:
    """Without a page size of its own, a list is fetched in pages as large as the limit allows, not the API's 10."""
    return dict(query) if query.get("limit") is not None else {**query, "limit": min(limit, MAX_PAGE_SIZE)}


class _Listing:
    """Where a list is and how it was asked for: what it takes to ask for another of its pages."""

    def __init__(
        self, template: str, id: str | None, query: Mapping[str, object], request_options: RequestOptions | None
    ) -> None:
        self.template = template
        self.id = id
        self.query = dict(query)
        self.request_options = request_options

    @property
    def path(self) -> str:
        return self.template if self.id is None else path_of(self.template, self.id)


class _PageData(Generic[T]):
    data: list[T]
    """The items of this page."""
    has_more: bool
    has_previous: bool | None
    next_cursor: str | None
    previous_cursor: str | None
    last_response: LastResponse

    def __init__(self, listing: _Listing, query: Mapping[str, object], answer: Any) -> None:
        response = last_response(answer)
        body = as_dict(answer) or {}
        data = as_list(body.get("data"))
        if data is None:
            raise VentiPayUnknownError(
                f"The Venti API answered {response.status} to a list without its data",
                status=response.status,
                request_id=response.request_id,
                headers=response.headers,
            )
        self._listing = listing
        self._query = dict(query)
        self.data = cast("list[T]", data)
        self.has_more = body.get("has_more") is True
        self.has_previous = body.get("has_previous")
        self.next_cursor = body.get("next_cursor")
        self.previous_cursor = body.get("previous_cursor")
        self.last_response = response

    def __repr__(self) -> str:
        return f"<{type(self).__name__} of {len(self.data)} items, has_more={self.has_more}>"

    def _items(self) -> list[T]:
        """The items in the order the walk gives them."""
        return list(reversed(self.data)) if _is_backward(self._query) else self.data

    def _next_query(self) -> dict[str, object] | None:
        """The query of the page after this one in the direction of the walk, or None when this is the last."""
        # The API reports each direction on its own: has_more and next_cursor
        # forward, has_previous and previous_cursor backward.
        backward = _is_backward(self._query)
        if not self.data or not (self.has_previous if backward else self.has_more):
            return None
        if backward:
            cursor = self.previous_cursor if self.previous_cursor is not None else _id_of(self.data[0])
            return None if cursor is None else {**self._query, "ending_before": cursor}
        cursor = self.next_cursor if self.next_cursor is not None else _id_of(self.data[-1])
        if cursor is None:
            return None
        return {
            **{name: value for name, value in self._query.items() if name != "ending_before"},
            "starting_after": cursor,
        }


class Page(_PageData[T]):
    """One page of a list. Iterating it gives every item from this page on, across pages."""

    def __init__(self, client: APIClient, listing: _Listing, query: Mapping[str, object], answer: Any) -> None:
        self._client = client
        super().__init__(listing, query, answer)

    def __iter__(self) -> Iterator[T]:
        return self._walk(None)

    def _walk(self, limit: int | None) -> Iterator[T]:
        page = self
        while True:
            yield from page._items()
            query = page._next_query()
            if query is None:
                return
            page = _fetch(self._client, self._listing, query if limit is None else _page_size(query, limit))

    def to_list(self, *, limit: int) -> list[T]:
        """Every item from this page on, across pages, up to `limit`."""
        taken: list[T] = []
        if _check_limit(limit) == 0:
            return taken
        for item in self._walk(limit):
            taken.append(item)
            if len(taken) >= limit:
                break
        return taken


def _fetch(client: APIClient, listing: _Listing, query: Mapping[str, object]) -> Page[Any]:
    answer = client.request("GET", listing.path, query=query, request_options=listing.request_options)
    return Page(client, listing, query, answer)


class AsyncPage(_PageData[T]):
    """One page of a list. Iterating it with `async for` gives every item from this page on, across pages."""

    def __init__(self, client: AsyncAPIClient, listing: _Listing, query: Mapping[str, object], answer: Any) -> None:
        self._client = client
        super().__init__(listing, query, answer)

    async def _itself(self) -> AsyncPage[T]:
        return self

    def __aiter__(self) -> AsyncIterator[T]:
        return _AsyncItems(self._itself, None)

    async def to_list(self, *, limit: int) -> list[T]:
        """Every item from this page on, across pages, up to `limit`."""
        return await _take(self._itself, _check_limit(limit))


async def _fetch_async(client: AsyncAPIClient, listing: _Listing, query: Mapping[str, object]) -> AsyncPage[Any]:
    answer = await client.request("GET", listing.path, query=query, request_options=listing.request_options)
    return AsyncPage(client, listing, query, answer)


class _AsyncItems(AsyncIterator[T]):
    """
    Every item from a page on, across pages. An iterator and not a generator:
    a loop that stops before the end leaves nothing open behind it.
    """

    def __init__(self, first: Callable[[], Awaitable[AsyncPage[T]]], limit: int | None) -> None:
        self._first = first
        self._limit = limit
        self._page: AsyncPage[T] | None = None
        self._items: Iterator[T] = iter(())

    async def _following(self) -> AsyncPage[T] | None:
        """The page after the one being read, or None after the last."""
        page = self._page
        if page is None:
            return await self._first()
        query = page._next_query()  # pyright: ignore[reportPrivateUsage]
        if query is None:
            return None
        if self._limit is not None:
            query = _page_size(query, self._limit)
        return await _fetch_async(page._client, page._listing, query)  # pyright: ignore[reportPrivateUsage]

    async def __anext__(self) -> T:
        while True:
            for item in self._items:
                return item
            page = await self._following()
            if page is None:
                raise StopAsyncIteration
            self._page = page
            self._items = iter(page._items())  # pyright: ignore[reportPrivateUsage]


async def _take(first: Callable[[], Awaitable[AsyncPage[T]]], limit: int) -> list[T]:
    taken: list[T] = []
    if limit == 0:
        return taken
    async for item in _AsyncItems(first, limit):
        taken.append(item)
        if len(taken) >= limit:
            break
    return taken


class AsyncPaginator(Generic[T]):
    """
    A list of the asynchronous client, before it is asked for: await it for its
    first page, or iterate it with `async for` for every item.
    """

    def __init__(self, client: AsyncAPIClient, listing: _Listing) -> None:
        self._client = client
        self._listing = listing
        self._first: AsyncPage[T] | None = None

    # The request is sent once, whether the list is awaited, iterated or both.
    async def _first_page(self) -> AsyncPage[T]:
        if self._first is None:
            self._first = await _fetch_async(self._client, self._listing, self._listing.query)
        return self._first

    def __await__(self) -> Generator[Any, None, AsyncPage[T]]:
        return self._first_page().__await__()

    def __aiter__(self) -> AsyncIterator[T]:
        return _AsyncItems(self._first_page, None)

    async def to_list(self, *, limit: int) -> list[T]:
        """Every item, across pages, up to `limit`."""

        # Not asked for yet, the first page too is as large as the limit allows.
        async def large_first_page() -> AsyncPage[T]:
            return await _fetch_async(self._client, self._listing, _page_size(self._listing.query, limit))

        return await _take(self._first_page if self._first is not None else large_first_page, _check_limit(limit))


def list_page(
    client: APIClient,
    template: str,
    id: str | None,
    query: Mapping[str, object],
    request_options: RequestOptions | None,
) -> Page[Any]:
    """The first page of a list, asked for now. What a generated `list` method calls."""
    listing = _Listing(template, id, query, request_options)
    return _fetch(client, listing, listing.query)


def list_page_async(
    client: AsyncAPIClient,
    template: str,
    id: str | None,
    query: Mapping[str, object],
    request_options: RequestOptions | None,
) -> AsyncPaginator[Any]:
    """The same for the asynchronous client: asked for when awaited or iterated. What a generated `list` method calls."""
    return AsyncPaginator(client, _Listing(template, id, query, request_options))
