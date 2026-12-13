"""What comes back from the API, read without trusting its shape."""

from __future__ import annotations

import json
from typing import Any

# An answer with no body at all, which is not the same as one that says `null`.
EMPTY = object()


def parse(content: bytes) -> object:
    """The body of an answer: what its JSON says, or its text when it is not JSON."""
    if content == b"":
        return EMPTY
    try:
        return json.loads(content)
    except ValueError:
        return content.decode("utf-8", "replace")


# The two places where what a check narrows to has no types of its own, which a strict checker reports.


def as_dict(value: object) -> dict[str, Any] | None:
    return value if isinstance(value, dict) else None  # pyright: ignore[reportUnknownVariableType]


def as_list(value: object) -> list[Any] | None:
    return value if isinstance(value, list) else None  # pyright: ignore[reportUnknownVariableType]
