"""
What a generated method does with its arguments before the request: the id
into the path, and each parameter to the query string, the body or the form.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from typing import IO, cast
from urllib.parse import quote

from typing_extensions import TypedDict

from ._errors import VentiPayError

FileContent = bytes | IO[bytes] | os.PathLike[str]
FileInput = FileContent | tuple[str, FileContent] | tuple[str, FileContent, str]
"""
A file to upload: its bytes, a file opened in binary mode or a path, or a tuple
of `(filename, content)` or `(filename, content, content_type)` to name it.
"""

UploadFile = tuple[str, tuple[str, bytes, str]]


class NoParams(TypedDict):
    """The parameters of a method the API's reference gives none."""


# What `request_options` takes. Given as a parameter of the API instead, an idempotency key would
# travel in the body, where the API does not read it, and the request would not be the safe one asked for.
REQUEST_OPTIONS = ("idempotency_key", "timeout", "max_retries", "headers")

_DEFAULT_FILENAME = "upload"
_DEFAULT_CONTENT_TYPE = "application/octet-stream"
_ID = "{id}"


def path(template: str, id: str) -> str:
    """
    The path of an object. An empty id would turn `/checkouts/{id}` into
    `/checkouts/`, the list, and `.` or `..` are resolved away by the URL, to
    the list or to another resource: either way the answer would not be the
    object asked for.
    """
    if not isinstance(id, str) or id == "":  # pyright: ignore[reportUnnecessaryIsInstance]
        raise VentiPayError("An id is required, as a non-empty string")
    if id in (".", ".."):
        raise VentiPayError(f'"{id}" is not an id')
    return template.replace(_ID, quote(id, safe="-_.!~*'()"))


def check_params(params: Mapping[str, object]) -> Mapping[str, object]:
    """The parameters of a method, refused when one of them is an option of the request given in their place."""
    for name in REQUEST_OPTIONS:
        if name in params:
            raise VentiPayError(
                f'{name} is an option of the request, not a parameter of the API: request_options={{"{name}": ...}}'
            )
    return params


def split_params(
    params: Mapping[str, object], query_names: Sequence[str]
) -> tuple[dict[str, object] | None, dict[str, object] | None]:
    """
    A write takes its parameters together. The few the API reads from the query
    string (`expand`, ...) are named by the generated method; everything else
    is the body.
    """
    check_params(params)
    query = {name: value for name, value in params.items() if name in query_names}
    body = {name: value for name, value in params.items() if name not in query_names}
    return query or None, body or None


def _content(value: object, name: str) -> tuple[bytes, str | None]:
    """The bytes of a file, read here so a retry sends them again, and the name it has on disk."""
    if isinstance(value, (bytes, bytearray)):
        return bytes(value), None
    if isinstance(value, os.PathLike):
        location = os.fspath(cast("os.PathLike[str]", value))
        with open(location, "rb") as file:
            return file.read(), os.path.basename(location)
    read = getattr(value, "read", None)
    if callable(read):
        content = read()
        if isinstance(content, bytes):
            on_disk = getattr(value, "name", None)
            return content, os.path.basename(on_disk) if isinstance(on_disk, str) else None
    raise VentiPayError(
        f'"{name}" must be bytes, a file opened in binary mode, a path, or a tuple of (filename, content)'
    )


def _file(value: object, name: str) -> tuple[str, bytes, str]:
    if isinstance(value, tuple):
        parts = cast("tuple[object, ...]", value)
        if len(parts) not in (2, 3) or not all(isinstance(part, str) for part in (parts[0], *parts[2:])):
            raise VentiPayError(f'"{name}" as a tuple is (filename, content) or (filename, content, content_type)')
        content, _ = _content(parts[1], name)
        return str(parts[0]), content, str(parts[2]) if len(parts) == 3 else _DEFAULT_CONTENT_TYPE
    content, on_disk = _content(value, name)
    return on_disk or _DEFAULT_FILENAME, content, _DEFAULT_CONTENT_TYPE


def split_multipart(
    params: Mapping[str, object], file_names: Sequence[str]
) -> tuple[dict[str, str] | None, list[UploadFile] | None]:
    """An upload: the parameters that are files, named by the generated method, and the form's other fields."""
    data: dict[str, str] = {}
    files: list[UploadFile] = []
    for name, value in check_params(params).items():
        if name not in file_names:
            if not isinstance(value, str):
                raise VentiPayError(f'"{name}" must be a string to go in a form')
            data[name] = value
            continue
        several = cast("list[object]", value) if isinstance(value, list) else [value]
        files.extend((name, _file(item, name)) for item in several)
    return data or None, files or None
