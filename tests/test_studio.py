import json

import pytest
from fastapi import HTTPException

from app.api import studio


def test_report_library(tmp_path, monkeypatch):
    co = "甲"
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"r.pdf": {"company": co, "ticker": "01"}}))
    monkeypatch.setenv("QUARTERLY_STATE", str(state))
    monkeypatch.setenv("STUDIO_REPORTS", str(tmp_path))
    (tmp_path / "甲.md").write_text("自动", encoding="utf8")
    (tmp_path / "甲-复核.md").write_text("复核", encoding="utf8")
    assert studio.catalog()[co]["reports"] == {"初稿": "自动", "人工复核": "复核"}
    with pytest.raises(HTTPException):
        studio.book("其他")


def test_pdf_catalog_only(tmp_path, monkeypatch):
    pymupdf = pytest.importorskip("pymupdf")

    monkeypatch.setenv("QUARTERLY_REPORT_ROOT", str(tmp_path))
    files = {1: {"source": "r.pdf"}, 2: {"source": "../x.pdf"}, 3: {"source": "r.md"}}
    monkeypatch.setattr(studio, "book", lambda _: files)
    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 72), "Operating profit")
        doc.save(tmp_path / "r.pdf")
    assert "Operating profit" in studio.excerpt("A", 0, 1)["text"]
    for index in (-1, 1, 2, 3):
        with pytest.raises(HTTPException):
            studio.pdf("A", index)
    with pytest.raises(HTTPException):
        studio.excerpt("A", 0, 2)
