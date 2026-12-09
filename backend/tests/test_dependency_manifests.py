"""`requirements.txt` and `pyproject.toml` must name the same packages.

Two manifests, two install paths. The container and CI run `uv sync` against
`pyproject.toml`; the documented Windows host setup runs
`pip install -r requirements.txt` (README, "Create the backend virtual
environment"). Nothing kept them together, and four packages had gone missing
from the pip side by the time this was written:

    argon2-cffi      auth/passwords.py, so the API could not import at all
    beautifulsoup4   hubspot_scraper/extraction.py, reached by refresh/sweep.py
    markdownify      the same
    tenacity         hubspot_scraper/fetching.py

A host backend installed by following the README could not start. The drift is
silent because every other path installs through uv, so nobody who ran the
container ever saw it.

Names only, not versions. The pip file is allowed to be looser or tighter on a
bound; what it may not do is leave a package out or invent one.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent

#: `argon2-cffi` and `argon2_cffi` are the same package to pip.
def _normalise(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).strip().lower()


def _package(requirement: str) -> str:
    """The name out of a requirement, dropping any extras, marker or bound."""
    return _normalise(re.split(r"[<>=\[!~; ]", requirement.strip(), maxsplit=1)[0])


def declared_dependencies() -> set[str]:
    data = tomllib.loads((BACKEND / "pyproject.toml").read_text(encoding="utf-8"))
    return {_package(item) for item in data["project"]["dependencies"]}


def pinned_dependencies() -> set[str]:
    lines = (BACKEND / "requirements.txt").read_text(encoding="utf-8").splitlines()
    return {
        _package(line)
        for line in lines
        if line.strip() and not line.lstrip().startswith("#")
    }


def test_the_pip_file_names_every_declared_dependency():
    missing = sorted(declared_dependencies() - pinned_dependencies())

    assert not missing, (
        "backend/requirements.txt is missing "
        f"{', '.join(missing)}. A host backend installed from it cannot start. "
        "Add them there as well as in pyproject.toml."
    )


def test_the_pip_file_invents_nothing():
    extra = sorted(pinned_dependencies() - declared_dependencies())

    assert not extra, (
        f"backend/requirements.txt names {', '.join(extra)}, which is not a "
        "declared dependency. Declare it in pyproject.toml or drop it here."
    )


def test_the_optional_extra_stays_out_of_the_pip_file():
    """The sanitizer extra pulls torch. Only the image installs it."""
    data = tomllib.loads((BACKEND / "pyproject.toml").read_text(encoding="utf-8"))
    sanitizer = {_package(item) for item in data["project"]["optional-dependencies"]["sanitizer"]}

    assert not sanitizer & pinned_dependencies()
