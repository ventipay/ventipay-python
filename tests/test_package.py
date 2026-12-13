"""What is published: the wheel and the source distribution, built here as the release builds them."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tarfile
import zipfile
from email import message_from_string
from pathlib import Path

import pytest

import ventipay
from ventipay import VERSION

ROOT = Path(__file__).parent.parent
MODULES = sorted(path.name for path in (ROOT / "src" / "ventipay").glob("*.py"))


@pytest.fixture(scope="session")
def distributions(tmp_path_factory: pytest.TempPathFactory) -> Path:
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv builds the package")
    out = tmp_path_factory.mktemp("dist")
    subprocess.run([uv, "build", "--quiet", "--out-dir", str(out), str(ROOT)], check=True)
    return out


def test_the_wheel_holds_the_library_its_type_marker_and_nothing_else(distributions: Path) -> None:
    with zipfile.ZipFile(distributions / f"ventipay-{VERSION}-py3-none-any.whl") as wheel:
        names = wheel.namelist()
        metadata = message_from_string(wheel.read(f"ventipay-{VERSION}.dist-info/METADATA").decode())

    library = sorted(name for name in names if not name.startswith(f"ventipay-{VERSION}.dist-info/"))
    assert library == sorted(f"ventipay/{name}" for name in [*MODULES, "py.typed"])
    assert f"ventipay-{VERSION}.dist-info/licenses/LICENSE" in names

    assert metadata["Name"] == "ventipay"
    assert metadata["Version"] == VERSION
    assert metadata["Requires-Python"] == ">=3.10"
    assert metadata["License-Expression"] == "MIT"
    assert sorted(metadata.get_all("Requires-Dist") or []) == [
        "anyio<5,>=3.5",
        "httpx<1,>=0.25",
        "typing-extensions>=4.7",
    ]
    # The page of the package is the README.
    assert metadata["Description-Content-Type"] == "text/markdown"
    assert (ROOT / "README.md").read_text(encoding="utf-8").strip() in str(metadata.get_payload())


def test_the_source_distribution_holds_what_it_takes_to_build_the_wheel_and_no_more(distributions: Path) -> None:
    with tarfile.open(distributions / f"ventipay-{VERSION}.tar.gz") as sdist:
        names = sorted(name.removeprefix(f"ventipay-{VERSION}/") for name in sdist.getnames())

    assert names == sorted(
        [".gitignore", "LICENSE", "PKG-INFO", "README.md", "pyproject.toml"]
        + [f"src/ventipay/{name}" for name in [*MODULES, "py.typed"]]
    )


def test_the_library_is_imported_from_the_wheel_as_it_will_be_once_installed(distributions: Path) -> None:
    wheel = distributions / f"ventipay-{VERSION}-py3-none-any.whl"
    script = (
        "import sys; sys.path.insert(0, sys.argv[1]); import ventipay;"
        "assert ventipay.__file__.startswith(sys.argv[1]), ventipay.__file__;"
        "venti = ventipay.VentiPay('key_test');"
        "print(ventipay.__version__, type(venti.checkouts).__name__, type(venti.webhooks).__name__)"
    )

    # From another directory, so the one imported is not the source next to this test.
    result = subprocess.run(
        [sys.executable, "-c", script, str(wheel)], capture_output=True, text=True, check=True, cwd=distributions
    )

    assert result.stdout.split() == [VERSION, "Checkouts", "Webhooks"]


def test_everything_the_package_exports_is_there_and_public() -> None:
    assert all(hasattr(ventipay, name) for name in ventipay.__all__)
    assert not [name for name in ventipay.__all__ if name.startswith("_") and name != "__version__"]
    assert ventipay.__version__ == VERSION
    assert len(ventipay.__all__) == len(set(ventipay.__all__))
