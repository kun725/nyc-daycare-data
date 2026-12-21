"""A violation we hold as "Not Corrected" must be read again from the state.

2026-12-21: the crawler skipped every visit it already held, so the status word
the state printed on the day of our first read stayed on the page for good.
Provider 661425, visit 2026-08-06: we showed 416.14(c) as open; the state's
checklist for that same visit said "Corrected". 6,455 items on 2,186 visits at
1,703 providers were held as "Not Corrected" that day.

Runs offline on the 441669 fixtures, clock pinned to 2026-11-20. The 2025
checklist fixture carries the state's words for the 2025-04-02 visit (all
Corrected), so a held copy of that visit edited to "Not Corrected" is exactly
the stale case.
"""
import copy
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import fetch_ocfs as fo  # noqa: E402
from test_ocfs_prior_years import FID, _setup  # noqa: E402

VISIT = "2025-04-02"


def _stale(entry, legacy=False):
    """The held entry as it looked before the fix: one visit frozen at the
    status words of its first read."""
    e = copy.deepcopy(entry)
    e.pop("status_recheck", None)
    v = next(i for i in e["inspections"] if i["date"] == VISIT)
    v.pop("status_checked", None)
    for item in v["violations"]:
        item["status"] = "Not Corrected"
    e["open_count"] = len(v["violations"])
    e["uncorrected"] = "; ".join(sorted(i["code"] for i in v["violations"]))
    if legacy:
        e.pop("open_basis", None)
        e["uncorrected"] = "Yes"
        e["open_count"] = 1
    return e


def _visit(e):
    return next(i for i in e["inspections"] if i["date"] == VISIT)


def test_a_held_uncorrected_item_is_read_again_and_takes_the_states_word(
        tmp_path, monkeypatch, capsys):
    calls, entry = _setup(tmp_path, monkeypatch)
    fo.scrape_profiles(delay=0)
    fresh = entry()
    n_items = len(_visit(fresh)["violations"])
    assert n_items >= 6

    # Nothing held as uncorrected: inside the refresh window nothing is asked.
    calls.clear()
    fo.scrape_profiles(delay=0, refresh_days=14)
    assert calls == []

    calls, entry = _setup(tmp_path, monkeypatch, cache={FID: _stale(fresh)})
    capsys.readouterr()
    fo.scrape_profiles(delay=0, refresh_days=14)       # jumps the window
    out = capsys.readouterr().out
    assert "uncorrected items never read again: 1 providers" in out
    assert any("year=2025" in u for u in calls)         # a settled year is opened again
    e = entry()
    v = _visit(e)
    assert len(v["violations"]) == n_items
    assert {i["status"] for i in v["violations"]} <= {"Corrected", "Corrected on-Site"}
    assert v["status_checked"] == "2026-11-20"
    assert e["open_count"] == 0 and e["uncorrected"] == "None"
    assert len(e["inspections"]) == 16                  # no visit added or lost
    assert f"1 held visits read again this run, {n_items} items no longer uncorrected" in out

    # Read once: the next run inside the window leaves the provider alone.
    calls.clear()
    fo.scrape_profiles(delay=0, refresh_days=14)
    assert calls == []


def test_a_read_that_yields_nothing_keeps_what_we_hold(tmp_path, monkeypatch):
    calls, entry = _setup(tmp_path, monkeypatch)
    fo.scrape_profiles(delay=0)
    stale = _stale(entry())
    held = copy.deepcopy(_visit(stale))

    calls, entry = _setup(tmp_path, monkeypatch, cache={FID: stale}, blank_checklist=True)
    fo.scrape_profiles(delay=0, refresh_days=14)
    e = entry()
    assert _visit(e) == held                            # same items, same words, no stamp
    assert e["open_count"] == len(held["violations"])
    assert len(e["inspections"]) == 16

    # The window jump happens once per provider, not on every run.
    calls.clear()
    fo.scrape_profiles(delay=0, refresh_days=14)
    assert calls == []


def test_no_checklist_budget_keeps_what_we_hold(tmp_path, monkeypatch):
    calls, entry = _setup(tmp_path, monkeypatch)
    fo.scrape_profiles(delay=0)
    stale = _stale(entry())
    held = copy.deepcopy(_visit(stale))
    calls, entry = _setup(tmp_path, monkeypatch, cache={FID: stale})
    fo.scrape_profiles(delay=0, refresh_days=14, checklist_budget=0)
    assert _visit(entry()) == held


def test_the_old_apps_total_yields_once_every_held_item_was_read_again(tmp_path, monkeypatch):
    calls, entry = _setup(tmp_path, monkeypatch)
    fo.scrape_profiles(delay=0)
    legacy = _stale(entry(), legacy=True)
    # Every other cited visit is itemized, as on a real provider. A cited visit
    # from the old app's time that the state lists without itemizing keeps the
    # flag (test_ocfs_detail_fill.py), and the fixture checklist itemizes one.
    for i in legacy["inspections"]:
        if i.get("had_violation") and not i.get("violations"):
            i.pop("not_itemized", None)
            i["violations"] = [{"code": "416.3(h)", "desc": "x", "status": "Corrected"}]
            i["status_checked"] = "2026-11-01"

    # A read that yields nothing: the old app's published total stands.
    calls, entry = _setup(tmp_path, monkeypatch, cache={FID: copy.deepcopy(legacy)},
                          blank_checklist=True)
    fo.scrape_profiles(delay=0, refresh_days=14)
    e = entry()
    assert e["uncorrected"] == "Yes" and e["open_count"] == 1
    assert e.get("open_basis") != "derived_v2"

    # The state's current page says Corrected: the count now comes from it.
    calls, entry = _setup(tmp_path, monkeypatch, cache={FID: legacy})
    fo.scrape_profiles(delay=0, refresh_days=14)
    e = entry()
    assert e["open_basis"] == "derived_v2"
    assert e["open_count"] == 0 and e["uncorrected"] == "None"


def test_apply_status_reread_is_all_or_nothing():
    insp = {"violations": [{"code": "416.14(c)", "desc": "x", "status": "Not Corrected"}]}
    before = copy.deepcopy(insp)
    assert fo._apply_status_reread(insp, [], dt.date(2026, 12, 21)) is None
    assert insp == before
    assert fo._apply_status_reread(
        insp, [("416.14(c)", "x", "Corrected", False)], dt.date(2026, 12, 21)) == 1
    assert insp["violations"][0]["status"] == "Corrected"
    assert insp["status_checked"] == "2026-12-21"
    # Still uncorrected at the state: stamped as read, word unchanged.
    insp2 = copy.deepcopy(before)
    assert fo._apply_status_reread(
        insp2, [("416.14(c)", "x", "Not Corrected", False)], dt.date(2026, 12, 21)) == 0
    assert insp2["violations"][0]["status"] == "Not Corrected"
    assert insp2["status_checked"] == "2026-12-21"
    assert fo._unchecked_open({"inspections": [before]}) and not fo._unchecked_open(
        {"inspections": [insp2]})


def test_a_prior_year_holding_an_uncorrected_item_stays_due():
    today = dt.date(2026, 11, 20)
    settled = {"hist_years": {"2025": "2026-11-01", "2024": "2026-11-01", "2023": "2026-11-01"},
               "hist_empty": {"2023": 2},
               "inspections": [
                   {"date": "2025-04-02", "violations": [{"code": "a", "status": "Corrected"}]},
                   {"date": "2024-03-01", "violations": []}]}
    assert fo._years_due(settled, today) == []
    settled["inspections"][0]["violations"][0]["status"] = "Not Corrected"
    assert fo._years_due(settled, today) == [2025]
