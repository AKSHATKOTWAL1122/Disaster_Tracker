"""Spec-driven development guard: every acceptance criterion has a test that names it.

ACs are written in specs/NNN-*/requirements.md as **S001-2.3**. A test covers one when
its docstring contains the ID. Withdrawn or superseded ACs are exempt.
"""

import ast
import re
import socket
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
AC_DEFINITION = re.compile(r"\*\*(S\d{3}-\d+\.\d+)\*\*")
AC_REFERENCE = re.compile(r"S\d{3}-\d+\.\d+")


def acceptance_criteria() -> dict[str, str]:
    """{AC id: requirements file} for every active AC in every spec."""
    found: dict[str, str] = {}
    for req in sorted(ROOT.glob("specs/*/requirements.md")):
        for line in req.read_text(encoding="utf-8").splitlines():
            for ac in AC_DEFINITION.findall(line):
                if re.search(r"withdrawn|superseded", line, re.IGNORECASE):
                    continue
                assert ac not in found, f"{ac} is defined twice ({found[ac]} and {req})"
                found[ac] = str(req.relative_to(ROOT))
    return found


def criteria_named_by_tests() -> set[str]:
    named: set[str] = set()
    for path in ROOT.glob("tests/**/test_*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith("test_"):
                named.update(AC_REFERENCE.findall(ast.get_docstring(node) or ""))
    return named


def test_every_acceptance_criterion_has_a_test():
    """S001-8.2: the suite fails if any acceptance criterion in any spec has no test naming it."""
    missing = sorted(set(acceptance_criteria()) - criteria_named_by_tests())
    assert not missing, f"acceptance criteria with no test: {missing}"


def test_tests_only_name_criteria_that_exist():
    """S001-8.2: a test can't claim to cover an AC that no spec defines (catches typos)."""
    unknown = sorted(criteria_named_by_tests() - set(acceptance_criteria()))
    assert not unknown, f"tests name criteria that no spec defines: {unknown}"


def test_the_checker_actually_finds_the_criteria():
    """S001-8.2: guard against the check passing because the pattern matched nothing."""
    criteria = acceptance_criteria()
    assert len([ac for ac in criteria if ac.startswith("S001-")]) >= 30
    assert "S001-8.2" in criteria


def test_offline_tests_cannot_reach_the_network():
    """S001-8.1: in the offline suite any network connection fails immediately."""
    with pytest.raises(RuntimeError, match="network"):
        socket.create_connection(("nominatim.openstreetmap.org", 443), timeout=1)
    with pytest.raises(RuntimeError, match="network"):
        socket.getaddrinfo("generativelanguage.googleapis.com", 443)


def test_offline_tests_have_no_api_key(monkeypatch):
    """S001-8.1: the offline suite runs with no API key in the environment."""
    import os
    assert "GOOGLE_API_KEY" not in os.environ
