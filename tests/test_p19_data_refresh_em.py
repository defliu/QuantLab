# coding=utf-8
"""P19 东财转债列表分页回归。"""

from __future__ import annotations

import json
import sys
import urllib.parse
from pathlib import Path

import pandas as pd
import pytest


PAPER_DIR = (
    Path(__file__).resolve().parents[1]
    / "projects"
    / "Project_19_可转债双低"
    / "paper"
)
if str(PAPER_DIR) not in sys.path:
    sys.path.insert(0, str(PAPER_DIR))

PROJECT_DIR = PAPER_DIR.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import paper.data_refresh as refresh  # noqa: E402


def make_response(rows, count, pages=1):
    return json.dumps(
        {
            "version": "test",
            "result": {
                "pages": pages,
                "data": rows,
                "count": count,
            },
            "success": True,
        }
    ).encode("utf-8")


def make_row(code):
    return {"SECURITY_CODE": code, "SECUCODE": code + ".SZ", "SECURITY_NAME_ABBR": code}


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False


def patch_fetch(monkeypatch, responses, captured=None):
    def fake_urlopen(url, timeout=60):
        if captured is not None:
            captured.append(url)
        if not responses:
            raise AssertionError("unexpected extra Eastmoney request")
        return FakeResponse(responses.pop(0))

    monkeypatch.setattr(refresh.urllib.request, "urlopen", fake_urlopen)


def test_em_cursor_pagination_concatenates_all_rows(monkeypatch):
    first = [make_row("%04d" % index) for index in range(500)]
    second = [make_row("%04d" % index) for index in range(500, 550)]
    captured = []
    patch_fetch(
        monkeypatch,
        [make_response(first, 550, 2), make_response(second, 50, 2)],
        captured,
    )

    result = refresh.fetch_em_list(page_size=500)

    assert len(result) == 550
    assert result["SECURITY_CODE"].tolist() == [
        row["SECURITY_CODE"] for row in first + second
    ]
    first_query = urllib.parse.urlparse(captured[0]).query
    second_query = urllib.parse.urlparse(captured[1]).query
    assert "filter=" in first_query
    assert urllib.parse.parse_qs(second_query)["filter"] == [
        '(SECURITY_CODE > "0499")'
    ]


def test_em_pagination_does_not_advance_fails_fast(monkeypatch):
    first = [make_row("%04d" % index) for index in range(500)]
    patch_fetch(
        monkeypatch,
        [make_response(first, 1000, 2), make_response(first, 500, 2)],
    )

    with pytest.raises(RuntimeError, match="第 2 页游标未推进"):
        refresh.fetch_em_list(page_size=500)


def test_em_empty_page_before_count_reached_fails_fast(monkeypatch):
    first = [make_row("%04d" % index) for index in range(500)]
    patch_fetch(
        monkeypatch,
        [make_response(first, 550, 2), make_response([], 50, 2)],
    )

    with pytest.raises(RuntimeError, match="第 2 页为空但仍有 50 条未返回"):
        refresh.fetch_em_list(page_size=500)


def test_em_total_count_mismatch_fails_fast(monkeypatch):
    rows = [make_row("100001"), make_row("100002")]
    patch_fetch(monkeypatch, [make_response(rows, 3, 1)])

    with pytest.raises(RuntimeError, match="行数不匹配：返回 2，首页 count=3"):
        refresh.fetch_em_list(page_size=500)


def test_em_cursor_regression_ignores_page_index(monkeypatch):
    first = [make_row("%04d" % index) for index in range(500)]
    second = [make_row("%04d" % index) for index in range(500, 550)]
    captured = []
    patch_fetch(
        monkeypatch,
        [make_response(first, 550, 2), make_response(second, 50, 2)],
        captured,
    )
    refresh.fetch_em_list(page_size=500)

    queries = [urllib.parse.parse_qs(urllib.parse.urlparse(url).query) for url in captured]
    assert all(query["pageIndex"] == ["1"] for query in queries)
    assert queries[1]["filter"] == ['(SECURITY_CODE > "0499")']
