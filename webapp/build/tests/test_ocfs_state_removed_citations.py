"""A cited visit the state now lists with no violations must stop showing them.

2026-12-29: provider 932097. We held the Self-Report visit of 2026-08-17 as
"Violations Found" with two items Not Corrected. The state's history page lists
that same visit with "Violations found: No" and its checklist has no item. Our
re-read kept the two items, because a read that yields no item changes nothing,
and the page showed them as open under a later clean inspection.

Offline on the 441669 fixtures (clock 2026-11-20). The 2025 history fixture is
edited so the visit of 2025-04-02 reads "Violations found: No", and the
checklist is served without items: the state's two pages as they were for
932097.
"""
import copy
import datetime as dt
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import fetch_ocfs as fo  # noqa: E402
from test_ocfs_prior_years import FID, _setup, fixture  # noqa: E402
from test_ocfs_status_reread import _stale, _visit  # noqa: E402

D1, D2 = dt.date(2026, 11, 20), dt.date(2026, 11, 21)
NO_ITEMS = "<div>Checklist items were not found for this inspection.</div>"


def _history_saying_no(year_page, visit_id):
    """The year page with one visit's 'Violations found' turned to No."""
    i = year_page.index(visit_id)
    j = year_page.rfind("Violations found", 0, i)
    k = year_page.index("Yes", j)
    assert k < i, "fixture layout changed: 'Yes' is not between the label and the id"
    return year_page[:k] + "No" + year_page[k + 3:]


def _state(monkeypatch, visit_id, says_no=True, items=False, checklist_error=False):
    base = fo._get_page

    def get(url, *a, **k):
        if "GetInspectionHistory?" in url and url.endswith("year=2025") and says_no:
            return _history_saying_no(base(url), visit_id)
        if "InspectionCheckList" in url and not items:
            if checklist_error:
                raise OSError("timed out")
            return NO_ITEMS
        return base(url, *a, **k)
    monkeypatch.setattr(fo, "_get_page", get)


def _held(tmp_path, monkeypatch):
    calls, entry = _setup(tmp_path, monkeypatch)
    fo.scrape_profiles(delay=0)
    stale = _stale(entry())
    return stale, copy.deepcopy(_visit(stale))


def test_the_history_fixture_edit_changes_only_the_one_visit(tmp_path, monkeypatch):
    stale, held = _held(tmp_path, monkeypatch)
    page = fixture(f"ocfs_history_{FID}_2025.html")
    before = {v["id"]: v["found"] for v in fo._parse_history_v2(page)}
    after = {v["id"]: v["found"] for v in fo._parse_history_v2(_history_saying_no(page, held["id"]))}
    assert before[held["id"]] is True and after[held["id"]] is False
    assert {k: v for k, v in before.items() if k != held["id"]} == \
           {k: v for k, v in after.items() if k != held["id"]}


def test_one_read_only_notes_it_and_a_second_day_moves_the_items_off(tmp_path, monkeypatch, capsys):
    stale, held = _held(tmp_path, monkeypatch)
    clock = [D1]
    calls, entry = _setup(tmp_path, monkeypatch, cache={FID: stale}, clock=clock)
    _state(monkeypatch, held["id"])

    fo.scrape_profiles(delay=0, refresh_days=14)
    e = entry()
    v = _visit(e)
    assert v["violations"] == held["violations"]                 # nothing taken on one read
    assert v["result"] == "Violations Found"
    assert v["no_cite"] == {"first": "2026-11-20", "last": "2026-11-20", "reads": 1}
    assert e["open_count"] == len(held["violations"])

    # the same day again: not asked twice, and a second read today is not a second day
    capsys.readouterr()
    fo.scrape_profiles(delay=0, refresh_days=14)
    assert _visit(entry())["no_cite"]["reads"] == 1

    clock[0] = D2
    capsys.readouterr()
    fo.scrape_profiles(delay=0, refresh_days=14)                 # queued by the note alone
    out = capsys.readouterr().out
    assert "listed without violations last time: 1 providers" in out
    e = entry()
    v = _visit(e)
    assert v["violations"] == [] and v["result"] == "No Violations Found"
    assert v["had_violation"] is False and v["status_checked"] == "2026-11-21"
    assert "no_cite" not in v
    assert v["retracted"]["items"] == held["violations"]         # kept, off the visit
    assert v["retracted"]["on"] == "2026-11-21" and v["retracted"]["first_seen"] == "2026-11-20"
    assert e["open_count"] == 0 and e["uncorrected"] == "None"
    assert len(e["inspections"]) == 16                           # the visit itself stays
    assert "citations removed by the state: 1 held visits now read 'No Violations Found'" in out
    assert "1 held with items moved off" in out

    # settled: nothing left to ask inside the window
    calls.clear()
    fo.scrape_profiles(delay=0, refresh_days=14)
    assert calls == []


def test_a_checklist_with_no_items_is_not_enough_while_the_history_says_yes(tmp_path, monkeypatch):
    # The rule that protects a held record from a bad page is unchanged.
    stale, held = _held(tmp_path, monkeypatch)
    clock = [D1]
    calls, entry = _setup(tmp_path, monkeypatch, cache={FID: stale}, clock=clock)
    _state(monkeypatch, held["id"], says_no=False)
    for day in (D1, D2):
        clock[0] = day
        stale_again = entry() if day == D2 else None
        fo.scrape_profiles(delay=0, refresh_days=0)
    v = _visit(entry())
    assert v["violations"] == held["violations"] and "no_cite" not in v and "retracted" not in v
    assert stale_again is not None


def test_a_checklist_that_fails_to_load_notes_nothing(tmp_path, monkeypatch):
    stale, held = _held(tmp_path, monkeypatch)
    clock = [D1]
    calls, entry = _setup(tmp_path, monkeypatch, cache={FID: stale}, clock=clock)
    _state(monkeypatch, held["id"], checklist_error=True)
    for day in (D1, D2):
        clock[0] = day
        fo.scrape_profiles(delay=0, refresh_days=0)
    v = _visit(entry())
    assert v["violations"] == held["violations"] and "no_cite" not in v and "retracted" not in v


def test_violations_listed_again_in_between_drop_the_note(tmp_path, monkeypatch):
    stale, held = _held(tmp_path, monkeypatch)
    clock = [D1]
    calls, entry = _setup(tmp_path, monkeypatch, cache={FID: stale}, clock=clock)
    _state(monkeypatch, held["id"])
    fo.scrape_profiles(delay=0, refresh_days=14)
    assert _visit(entry())["no_cite"]["reads"] == 1

    clock[0] = D2
    calls, entry = _setup(tmp_path, monkeypatch, cache={FID: entry()}, clock=clock)   # the state as it was
    fo.scrape_profiles(delay=0, refresh_days=14)
    v = _visit(entry())
    assert "no_cite" not in v and "retracted" not in v
    assert len(v["violations"]) == len(held["violations"])
    assert {i["status"] for i in v["violations"]} <= {"Corrected", "Corrected on-Site"}


def test_a_provider_rechecked_before_the_rule_is_read_once_more(tmp_path, monkeypatch, capsys):
    # 932097 had been re-read on 2026-12-24 and would not have come up again
    # until its 14-day turn.
    stale, held = _held(tmp_path, monkeypatch)
    stale["status_recheck"] = "2026-11-19"
    stale["complaints_read"] = "2026-11-19"
    stale["fetched_at"] = "2026-11-19T10:00:00+00:00"
    stale.pop("nocite_recheck", None)
    clock = [D1]
    calls, entry = _setup(tmp_path, monkeypatch, cache={FID: stale}, clock=clock)
    _state(monkeypatch, held["id"])
    fo.scrape_profiles(delay=0, refresh_days=14)
    assert calls != [] and _visit(entry())["no_cite"]["reads"] == 1
    assert entry()["nocite_recheck"] == "2026-11-20"


def test_note_no_cite_alone():
    v = {"id": "X", "result": "Violations Found", "had_violation": True, "not_itemized": True,
         "violations": [{"code": "416.1", "status": "Not Corrected"}]}
    assert fo._note_no_cite(v, D1) == "noted"
    assert fo._note_no_cite(v, D1) == "noted" and v["no_cite"]["reads"] == 1
    assert fo._nocite_pending({"inspections": [v]}, D2) and not fo._nocite_pending({"inspections": [v]}, D1)
    assert fo._note_no_cite(v, D2) == "retracted"
    assert v["violations"] == [] and "not_itemized" not in v and "no_cite" not in v
    assert re.fullmatch(r"\d{4}-\d\d-\d\d", v["retracted"]["on"])
