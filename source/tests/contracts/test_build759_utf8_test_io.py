"""Guard repository-owned fixture/source text from locale-dependent decoding."""

import ast
from pathlib import Path

import pytest

from tests.contracts.test_build666_documentation_matrix_readiness import (
    test_matrix_catalog_has_unique_locators_and_explicit_traceability_status as check_catalog,
)

pytestmark = pytest.mark.contract
ROOT = Path(__file__).resolve().parents[2]


def test_catalog_traceability_ignores_windows_cp1252_default(monkeypatch, tmp_path):
    # Reproduce the native Windows failure independent of the host locale.
    original_read_text = Path.read_text

    def windows_default(self, encoding=None, errors=None, **kwargs):
        return original_read_text(self, encoding=encoding or "cp1252", errors=errors, **kwargs)

    monkeypatch.setattr(Path, "read_text", windows_default)
    example = tmp_path / "utf8.txt"
    example.write_text("Festival: \u201d", encoding="utf-8")
    with pytest.raises(UnicodeDecodeError):
        original_read_text(example, encoding="cp1252")
    assert example.read_text(encoding="utf-8") == "Festival: \u201d"
    check_catalog()


def test_test_path_text_io_declares_encoding():
    implicit = []
    for source in (ROOT / "tests").rglob("*.py"):
        tree = ast.parse(source.read_text(encoding="utf-8-sig"), filename=str(source))
        for call in ast.walk(tree):
            if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
                continue
            minimum = {"read_text": 1, "write_text": 2}.get(call.func.attr)
            if minimum and len(call.args) < minimum and not any(
                keyword.arg == "encoding" for keyword in call.keywords
            ):
                implicit.append(f"{source.relative_to(ROOT)}:{call.lineno}")
    assert not implicit, "Locale-dependent test text I/O: " + ", ".join(implicit)
