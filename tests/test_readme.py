"""The README is the first code a merchant copies: its examples have to be Python, and name what exists."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import ventipay
from ventipay import VentiPay

README = (Path(__file__).parent.parent / "README.md").read_text(encoding="utf-8")
EXAMPLES = re.findall(r"```python\n(.*?)```", README, flags=re.DOTALL)


def test_every_example_is_python_that_parses() -> None:
    assert len(EXAMPLES) > 10
    for example in EXAMPLES:
        ast.parse(example)


def test_every_method_an_example_calls_is_one_the_client_has() -> None:
    venti = VentiPay("key_test")

    calls = set(re.findall(r"\bventi\.(\w+)\.(\w+)\(", README))

    assert len(calls) >= 5
    missing = [
        f"{resource}.{method}"
        for resource, method in sorted(calls)
        if not callable(getattr(getattr(venti, resource, None), method, None))
    ]
    assert missing == []


def test_everything_an_example_imports_from_the_package_is_exported() -> None:
    imported = {
        name.strip()
        for names in re.findall(r"^from ventipay import (.+)$", README, flags=re.MULTILINE)
        for name in names.split(",")
    }

    assert imported
    assert [name for name in sorted(imported) if name not in ventipay.__all__] == []
