"""
Query strings the way the API reads them: lists as `key[]=a&key[]=b`, nested
objects as `key[sub]=value`, dates as ISO 8601. An object or a list inside a
list takes its position (`key[0][sub]=value`), so each one stays apart from the
next. `None` is left out. Anything else that is not a plain value is refused: a
filter that silently disappears returns a list nobody asked for.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timezone
from typing import cast
from urllib.parse import quote

from ._errors import VentiPayError

Query = Mapping[str, object]

# What `encodeURIComponent` leaves as it is, so every library of Venti writes the same URL.
_UNRESERVED = "-_.!~*'()"


def _encode(text: str) -> str:
    return quote(text, safe=_UNRESERVED)


def _refusal(key: str) -> VentiPayError:
    return VentiPayError(f'The query parameter "{key}" must be a string, number, boolean, date, list or dict')


def iso_datetime(value: datetime, name: str) -> str:
    """An instant as the API writes it: UTC, to the millisecond."""
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        # A time without a zone would be sent as another instant than the one meant.
        raise VentiPayError(f"{name} is a datetime without a time zone: give it one, such as timezone.utc")
    utc = value.astimezone(timezone.utc)
    return f"{utc:%Y-%m-%dT%H:%M:%S}.{utc.microsecond // 1000:03d}Z"


def _number(value: float, key: str) -> str:
    if not math.isfinite(value):
        raise _refusal(key)
    return str(int(value)) if value.is_integer() else repr(value)


def _append(pairs: list[str], key: str, value: object) -> None:
    if value is None:
        return
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(cast("Sequence[object]", value)):
            nested = isinstance(item, (list, tuple, Mapping))
            _append(pairs, f"{key}[{index}]" if nested else f"{key}[]", item)
        return
    if isinstance(value, Mapping):
        for name, item in cast("Mapping[object, object]", value).items():
            if not isinstance(name, str):
                raise _refusal(key)
            _append(pairs, f"{key}[{name}]", item)
        return

    if isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, str):
        text = value
    elif isinstance(value, int):
        # Its number, whatever a subclass (an enum) prints itself as.
        text = str(int(value))
    elif isinstance(value, float):
        text = _number(value, key)
    elif isinstance(value, datetime):
        text = iso_datetime(value, f'The query parameter "{key}"')
    elif isinstance(value, date):
        text = value.isoformat()
    else:
        raise _refusal(key)
    pairs.append(f"{_encode(key)}={_encode(text)}")


def serialize_query(query: Query | None) -> str:
    pairs: list[str] = []
    for key, value in (query or {}).items():
        _append(pairs, key, value)
    return "&".join(pairs)
