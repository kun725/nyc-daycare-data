"""The state profile canary across a calendar year change.

2027-01-01: the state's history page with no year shows the current year only,
so on January 1 it listed nothing for a provider with five visits in 2026, and
the canary failed (data-repo run 53101520093) while the source was healthy.
These run offline against the canary's own helper with its fetch swapped out.
"""
import datetime
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import fetch_ocfs as fo  # noqa: E402
import test_canaries as tc  # noqa: E402

pytestmark = []          # offline: must run in the PR job, not only on schedule

FIX = os.path.join(os.path.dirname(__file__), "fixtures")
JAN1 = datetime.date(2027, 1, 1)


def _fixture(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return f.read()


# The state's page for a year with nothing on it, as captured.
EMPTY_YEAR = _fixture("ocfs_history_empty_year.html")
ERROR_PAGE = ("<html><body><h1>Error</h1><p>An error occurred while processing "
              "your request.</p></body></html>")


def _history_fixture():
    return _fixture("ocfs_history_71348.html")


def _serve(monkeypatch, pages):
    asked = []

    def fake_get(url, *a, **k):
        asked.append(url)
        return pages[url]
    monkeypatch.setattr(tc, "_get", fake_get)
    return asked


def test_january_first_reads_last_years_page(monkeypatch):
    full = _history_fixture()
    assert len(fo._parse_history_v2(full)) >= 3          # the fixture is a real year
    asked = _serve(monkeypatch, {
        fo.HIST_TMPL.format("71348"): EMPTY_YEAR,
        fo.YEAR_TMPL.format("71348", 2026): full,
    })
    visits = tc._recent_visits("71348", today=JAN1)
    assert len(visits) >= 3 and all(v["date"] for v in visits)
    assert asked == [fo.HIST_TMPL.format("71348"), fo.YEAR_TMPL.format("71348", 2026)]


def test_a_full_current_year_asks_for_nothing_else(monkeypatch):
    asked = _serve(monkeypatch, {fo.HIST_TMPL.format("71348"): _history_fixture()})
    visits = tc._recent_visits("71348", today=datetime.date(2026, 12, 1))
    assert len(visits) >= 3
    assert asked == [fo.HIST_TMPL.format("71348")]


def test_an_error_page_still_fails(monkeypatch):
    _serve(monkeypatch, {fo.HIST_TMPL.format("71348"): ERROR_PAGE})
    with pytest.raises(AssertionError, match="neither a visit"):
        tc._recent_visits("71348", today=JAN1)


def test_an_error_page_for_last_year_still_fails(monkeypatch):
    _serve(monkeypatch, {
        fo.HIST_TMPL.format("71348"): EMPTY_YEAR,
        fo.YEAR_TMPL.format("71348", 2026): ERROR_PAGE,
    })
    with pytest.raises(AssertionError, match="2026 history page"):
        tc._recent_visits("71348", today=JAN1)


def test_a_provider_with_no_visits_anywhere_comes_back_short(monkeypatch):
    pages = {fo.HIST_TMPL.format("71348"): EMPTY_YEAR}
    for y in (2026, 2025, 2024):
        pages[fo.YEAR_TMPL.format("71348", y)] = EMPTY_YEAR
    asked = _serve(monkeypatch, pages)
    assert tc._recent_visits("71348", today=JAN1) == []   # the canary's >= 3 then fails
    assert len(asked) == 1 + fo.HISTORY_YEARS
