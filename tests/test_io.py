from __future__ import annotations

import pytest

from okn_core.errors import DocumentReadError
from okn_core.io import read_document


def test_read_text(tmp_path) -> None:
    path = tmp_path / "doc.txt"
    path.write_text("Привет", encoding="utf-8")
    assert read_document(path) == "Привет"


def test_read_unsupported(tmp_path) -> None:
    path = tmp_path / "doc.xyz"
    path.write_text("x", encoding="utf-8")
    with pytest.raises(DocumentReadError):
        read_document(path)


def test_read_missing(tmp_path) -> None:
    with pytest.raises(DocumentReadError):
        read_document(tmp_path / "missing.txt")
