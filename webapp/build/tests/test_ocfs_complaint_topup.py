"""A short crawl queue is filled with providers whose complaint page is unread.

2026-12-27: complaint inspections are read only when a provider is crawled, and
a provider is crawled once per 14-day window. The 23:13Z capture found 15
providers due, crawled them in minutes, and ended with 3,821 providers'
complaint pages still unread and 100 minutes of budget unused. Complaint
citations since August were missing from those pages until each provider's
turn came round.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import fetch_ocfs as fo  # noqa: E402


def _cache():
    return {
        "1": {"fetched_at": "2026-12-20T00:00:00+00:00"},
        "2": {"fetched_at": "2026-12-18T00:00:00+00:00"},
        "3": {"fetched_at": "2026-12-26T00:00:00+00:00", "complaints_read": "2026-12-26"},
        "4": {"fetched_at": "2026-12-19T00:00:00+00:00"},
        "5": {},  # never crawled: the due list already takes these first
    }


ALL = ["1", "2", "3", "4", "5"]


def test_short_queue_is_filled_longest_unread_first():
    assert fo._complaint_topup([], ALL, _cache(), 2) == ["2", "4"]


def test_read_pages_and_never_crawled_providers_are_not_added():
    got = fo._complaint_topup([], ALL, _cache(), 10)
    assert got == ["2", "4", "1"]


def test_a_provider_already_due_is_not_added_twice():
    assert fo._complaint_topup(["2"], ALL, _cache(), 3) == ["4", "1"]


def test_full_queue_gets_nothing():
    assert fo._complaint_topup(["a", "b", "c"], ALL, _cache(), 3) == []
    assert fo._complaint_topup(["a", "b", "c", "d"], ALL, _cache(), 3) == []


def test_zero_turns_it_off():
    assert fo._complaint_topup([], ALL, _cache(), 0) == []


def test_scrape_profiles_queues_the_topup(monkeypatch, tmp_path, capsys):
    """The real crawl function must use it: with nobody due, the unread
    provider is fetched and the read one is not."""
    import json
    reg = {"a": {"facility_id": "111", "program_type": "FDC"},
           "b": {"facility_id": "222", "program_type": "GFDC"}}
    import datetime as dt
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    cache = {"111": {"fetched_at": now, "inspections": [], "status_recheck": "x",
                     "detail_recheck": "x"},
             "222": {"fetched_at": now, "inspections": [], "complaints_read": "2026-12-26",
                     "status_recheck": "x", "detail_recheck": "x"}}
    out = tmp_path / "reg.json"
    pc = tmp_path / "cache.json"
    out.write_text(json.dumps(reg), encoding="utf-8")
    pc.write_text(json.dumps(cache), encoding="utf-8")
    monkeypatch.setattr(fo, "OUT", str(out))
    monkeypatch.setattr(fo, "PROFILE_CACHE", str(pc))
    asked = []

    def _stop(url, *a, **k):
        asked.append(url)
        raise RuntimeError("offline test")

    monkeypatch.setattr(fo, "_get_page", _stop)
    monkeypatch.setattr(fo.time, "sleep", lambda *_: None)
    try:
        fo.scrape_profiles(refresh_days=14, delay=0)
    except SystemExit:
        pass
    text = capsys.readouterr().out
    assert "complaint page top-up: 1 providers" in text
    assert any("111" in u for u in asked)
    assert not any("222" in u for u in asked)
