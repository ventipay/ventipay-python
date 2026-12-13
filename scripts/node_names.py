"""
Writes tests/fixtures/names.json: the name every operation of openapi/venti.json has in the
Node.js library, in snake_case. A test holds this library's methods to it, so a call reads
the same in both.

    uv run python scripts/node_names.py ../ventipay-node

The names come from the Node.js library's own generator, given the document of this
repository: run it after refreshing openapi/venti.json, next to `scripts/generate.py`.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC_PATH = ROOT / "openapi" / "venti.json"
NAMES_PATH = ROOT / "tests" / "fixtures" / "names.json"

# Prints `[[key, resource, method], ...]` for the document it is given. The document goes first:
# the generator writes its files when it finds itself as the first argument, as the script being run.
NODE_SCRIPT = """
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
const [document, generator] = process.argv.slice(1);
const { generate } = await import(pathToFileURL(generator));
const { operations } = generate(JSON.parse(readFileSync(document, 'utf8')));
// A method the Node.js library keeps from its 1.x that the document does not describe has no place here.
const described = operations.filter((operation) => !operation.undocumented);
console.log(JSON.stringify(described.map((operation) => [
  `${operation.method.toUpperCase()} ${operation.route}`, operation.resource, operation.name,
])));
"""


def snake_case(name: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()


def method_name(name: str) -> str:
    """`delete` is a reserved word in JavaScript, where the method is `del`. It is not one here."""
    words = snake_case(name).split("_")
    return "_".join(["delete" if words[0] == "del" else words[0], *words[1:]])


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("Usage: uv run python scripts/node_names.py <path to ventipay-node>")
    generator = Path(sys.argv[1]).resolve() / "scripts" / "generate.mjs"
    if not generator.is_file():
        sys.exit(f"{generator} is not there: give the path to a checkout of ventipay-node")

    printed = subprocess.run(
        ["node", "--input-type=module", "--eval", NODE_SCRIPT, str(SPEC_PATH), str(generator)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    names = {key: f"{snake_case(resource)}.{method_name(name)}" for key, resource, name in json.loads(printed)}

    NAMES_PATH.write_text(json.dumps(names, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"Wrote the names of {len(names)} operations to {NAMES_PATH.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
