"""Room left in a short crawl queue goes to providers holding an uncorrected item.

2026-12-31: the daily match check found provider 938874 showing "Not
Corrected" for an item the state's checklist page listed as "Corrected". Our
copy had been read two days earlier, and nothing would have read it again for
twelve more: a provider is crawled once per 14-day window. 603 listed
providers held an uncorrected item that day; reading them every few days fits
in the room the complaint backfill leaves as it finishes.
"""
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import fetch_ocfs as fo  # noqa: E402

NOW = dt.datetime(2026, 12, 31, 12, 0, tzinfo=dt.timezone.utc)
OPEN = [{"id": "v1", "date": "2026-11-20",
         "violations": [{"code": "416.11(b)(1)(ii)", "status": "Not Corrected"}]}]
AGAIN = [{"id": "v2", "date": "2026-10-01",
          "violations": [{"code": "416.8(a)", "status": "Prior Violation - observed again"}]}]
FIXED = [{"id": "v3", "date": "2026-11-20",
          "violations": [{"code": "416.11(b)(1)(ii)", "status": "Corrected"}]}]


def _cache():
    return {
        "1": {"fetched_at": "2026-12-25T00:00:00+00:00", "inspections": OPEN},
        "2": {"fetched_at": "2026-12-20T00:00:00+00:00", "inspections": AGAIN},
        "3": {"fetched_at": "2026-12-19T00:00:00+00:00", "inspections": FIXED},   # nothing open
        "4": {"fetched_at": "2026-12-30T00:00:00+00:00", "inspections": OPEN},    # read yesterday
        "5": {"inspections": OPEN},                                               # never crawled
        "6": {"fetched_at": "2026-12-22T00:00:00+00:00", "inspections": []},
    }


ALL = ["1", "2", "3", "4", "5", "6"]


def test_longest_unread_holder_of_an_open_item_comes_first():
    assert fo._open_topup([], ALL, _cache(), 10, 3, NOW) == ["2", "1"]


def test_only_the_room_left_is_filled():
    assert fo._open_topup([], ALL, _cache(), 1, 3, NOW) == ["2"]
    assert fo._open_topup(["a", "b"], ALL, _cache(), 3, 3, NOW) == ["2"]
    assert fo._open_topup(["a", "b", "c"], ALL, _cache(), 3, 3, NOW) == []


def test_a_provider_already_in_the_queue_is_not_added_twice():
    assert fo._open_topup(["2"], ALL, _cache(), 10, 3, NOW) == ["1"]


def test_a_read_inside_the_wait_is_left_alone():
    """Provider 4 was read a day ago. With a one-day wait it would qualify."""
    assert "4" not in fo._open_topup([], ALL, _cache(), 10, 3, NOW)
    assert "4" in fo._open_topup([], ALL, _cache(), 10, 1, NOW)


def test_zero_days_or_zero_room_turns_it_off():
    assert fo._open_topup([], ALL, _cache(), 10, 0, NOW) == []
    assert fo._open_topup([], ALL, _cache(), 0, 3, NOW) == []


def test_the_real_holdings_of_2026_12_31_fit_in_the_spare_room():
    """603 holders, 300 a run, three runs a day: with 170 due from the window
    and no complaint page left, each run takes 130 and none waits a week."""
    cache = {str(n): {"fetched_at": f"2026-12-{10 + n % 15:02d}T00:00:00+00:00",
                      "inspections": OPEN} for n in range(603)}
    fids = list(cache)
    due = [f"due{n}" for n in range(170)]
    got = fo._open_topup(due, fids, cache, 300, 3, NOW)
    assert len(got) == 130
    assert cache[got[0]]["fetched_at"] <= cache[got[-1]]["fetched_at"]


def _run(monkeypatch, tmp_path, capsys, days):
    reg = {"a": {"facility_id": "111", "program_type": "FDC"},
           "b": {"facility_id": "222", "program_type": "GFDC"},
           "c": {"facility_id": "333", "program_type": "FDC"}}
    old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=5)).isoformat()
    new = dt.datetime.now(dt.timezone.utc).isoformat()
    done = {"complaints_read": "2026-12-26", "status_recheck": "x", "detail_recheck": "x",
            "nocite_recheck": "x"}
    checked = [dict(OPEN[0], status_checked="2026-12-26")]
    cache = {"111": dict(done, fetched_at=old, inspections=checked),     # open item, read 5 days ago
             "222": dict(done, fetched_at=new, inspections=checked),     # open item, read today
             "333": dict(done, fetched_at=old, inspections=FIXED)}       # nothing open
    out, pc = tmp_path / "reg.json", tmp_path / "cache.json"
    out.write_text(json.dumps(reg), encoding="utf-8")
    pc.write_text(json.dumps(cache), encoding="utf-8")
    monkeypatch.setattr(fo, "OUT", str(out))
    monkeypatch.setattr(fo, "PROFILE_CACHE", str(pc))
    monkeypatch.setattr(fo, "OPEN_REREAD_DAYS", days)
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
    return capsys.readouterr().out, asked


def test_scrape_profiles_queues_the_holder_and_nobody_else(monkeypatch, tmp_path, capsys):
    text, asked = _run(monkeypatch, tmp_path, capsys, 3)
    assert "open item top-up: 1 providers" in text
    assert any("111" in u for u in asked)
    assert not any("222" in u for u in asked)
    assert not any("333" in u for u in asked)


def test_scrape_profiles_with_the_switch_off_asks_for_nobody(monkeypatch, tmp_path, capsys):
    text, asked = _run(monkeypatch, tmp_path, capsys, 0)
    assert "open item top-up: 0 providers" in text
    assert asked == []
