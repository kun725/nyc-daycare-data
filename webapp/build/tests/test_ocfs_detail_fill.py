"""A cited visit we hold must carry the item list the state publishes for it,
and the old app's "uncorrected" flag must not outlive what the state shows now.

2026-12-21: the crawler before this one stored cited visits as bare rows
("Violations Found", nothing else), and this one skipped every visit it already
held: 6,759 cited visits on 2,845 listed providers had no item list. Wherever
no held item was open, the old app's provider flag stood in as the count. Read
at the state that day:
  71348   flag says uncorrected; every item on every visit is Corrected
  733353  flag shown as "1"; twelve items Not Corrected on two bare June visits
  316682  two items Not Corrected on a bare 2024 visit

Offline on the 441669 fixtures, clock 2026-11-20. The checklist fixture holds
the state's words for the 2025-04-02 visit (all Corrected or Corrected on-Site).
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
TODAY = dt.date(2026, 11, 20)


def _fresh(tmp_path, monkeypatch):
    calls, entry = _setup(tmp_path, monkeypatch)
    fo.scrape_profiles(delay=0)
    return entry()


def _visit(e, date=VISIT):
    return next(i for i in e["inspections"] if i["date"] == date)


def _bare(entry, date=VISIT):
    """The row as the earlier crawler left it."""
    e = copy.deepcopy(entry)
    v = _visit(e, date)
    for k in ("violations", "status_checked", "not_itemized", "details_pending"):
        v.pop(k, None)
    return e


def _all_itemized(entry):
    """Every cited visit carries items the state calls corrected (the fixture
    checklist only itemizes one visit; the rest come back 'not itemized')."""
    e = copy.deepcopy(entry)
    for i in e["inspections"]:
        if i.get("had_violation") and not i.get("violations"):
            i.pop("not_itemized", None)
            i["violations"] = [{"code": "416.3(h)", "desc": "x", "status": "Corrected"}]
            i["status_checked"] = "2026-11-01"
    return e


def _on_flag(entry):
    e = copy.deepcopy(entry)
    e.pop("open_basis", None)
    e.pop("detail_recheck", None)
    e["uncorrected"], e["open_count"] = "Yes", 1
    return e


def test_a_first_read_stamps_the_day_the_states_words_were_read(tmp_path, monkeypatch):
    e = _fresh(tmp_path, monkeypatch)
    v = _visit(e)
    assert len(v["violations"]) >= 6 and v["status_checked"] == "2026-11-20"
    assert not fo._unchecked_open(e)


def test_a_bare_cited_visit_in_a_settled_year_gets_its_item_list(tmp_path, monkeypatch, capsys):
    fresh = _fresh(tmp_path, monkeypatch)
    n_items = len(_visit(fresh)["violations"])
    bare = _bare(fresh)
    assert fo._needs_detail(_visit(bare)) and 2025 in fo._years_due(bare, TODAY)
    assert 2025 not in fo._years_due(fresh, TODAY)

    calls, entry = _setup(tmp_path, monkeypatch, cache={FID: bare})
    capsys.readouterr()
    fo.scrape_profiles(delay=0)
    e = entry()
    v = _visit(e)
    assert len(v["violations"]) == n_items
    assert {i["status"] for i in v["violations"]} <= {"Corrected", "Corrected on-Site"}
    assert v["status_checked"] == "2026-11-20"
    assert len(e["inspections"]) == 16 and len({i["id"] for i in e["inspections"]}) == 16
    out = capsys.readouterr().out
    assert "1 held cited visits got theirs this run; 0 still without one" in out
    assert "0 new visits" in out                      # a filled row is not a new visit
    assert 2025 not in fo._years_due(e, TODAY)


def test_a_visit_the_state_does_not_itemize_is_marked_so_and_not_asked_for_again(tmp_path, monkeypatch):
    bare = _bare(_fresh(tmp_path, monkeypatch))
    calls, entry = _setup(tmp_path, monkeypatch, cache={FID: bare}, blank_checklist=True)
    fo.scrape_profiles(delay=0)
    v = _visit(entry())
    assert v.get("not_itemized") is True and not v.get("violations")
    assert not fo._needs_detail(v) and 2025 not in fo._years_due(entry(), TODAY)


def test_no_budget_leaves_the_row_waiting_and_the_next_crawl_fills_it(tmp_path, monkeypatch):
    bare = _bare(_fresh(tmp_path, monkeypatch))
    calls, entry = _setup(tmp_path, monkeypatch, cache={FID: bare})
    fo.scrape_profiles(delay=0, checklist_budget=0)
    assert _visit(entry()).get("details_pending") is True
    assert len(entry()["inspections"]) == 16
    fo.scrape_profiles(delay=0)
    assert len(_visit(entry())["violations"]) >= 6


def test_a_bare_row_the_state_no_longer_lists_is_kept_and_marked(tmp_path, monkeypatch):
    e0 = _fresh(tmp_path, monkeypatch)
    e0["inspections"].append({"date": "2025-06-30", "type": "Monitoring", "id": "2025-I-GONE-000001",
                              "result": "Violations Found", "had_violation": True})
    calls, entry = _setup(tmp_path, monkeypatch, cache={FID: e0})
    fo.scrape_profiles(delay=0)
    e = entry()
    gone = next(i for i in e["inspections"] if i["id"] == "2025-I-GONE-000001")
    assert gone["not_listed"] == "2026-11-20" and len(e["inspections"]) == 17
    assert 2025 not in fo._years_due(e, TODAY)        # not asked for on its account again


def test_a_long_held_visit_never_gets_an_uncorrected_derived_from_a_grid_mark(tmp_path, monkeypatch):
    """The grid fallback reads the inspector's mark on the day of the visit. On
    a row held for months that would print a settled citation as open."""
    bare = _bare(_fresh(tmp_path, monkeypatch), "2026-04-20")
    calls, entry = _setup(tmp_path, monkeypatch, cache={FID: bare})
    monkeypatch.setattr(fo, "_parse_violation_blocks", lambda seg: [])
    monkeypatch.setattr(fo, "_parse_checklist_v2", lambda seg: [("416.4(a)", "x", "N", False)])
    fo.scrape_profiles(delay=0)
    v = _visit(entry(), "2026-04-20")
    assert not v.get("violations") and v.get("not_itemized") is True


def test_the_old_flag_is_retired_when_every_page_was_read_and_nothing_is_open(
        tmp_path, monkeypatch, capsys):
    """Provider 71348's shape: flag says uncorrected, every item is corrected."""
    flagged = _on_flag(_all_itemized(_fresh(tmp_path, monkeypatch)))
    assert fo._flag_open(flagged) and fo._years_due(flagged, TODAY) == [2025, 2024, 2023]
    calls, entry = _setup(tmp_path, monkeypatch, cache={FID: flagged})
    capsys.readouterr()
    fo.scrape_profiles(delay=0, refresh_days=14)          # jumps the window, once
    out = capsys.readouterr().out
    assert "old uncorrected flag: 1 providers" in out
    assert sorted(u.rsplit("year=", 1)[1] for u in calls if "GetInspectionHistory?" in u) == ["2023", "2024", "2025"]
    e = entry()
    assert e["open_basis"] == "derived_v2" and e["open_count"] == 0 and e["uncorrected"] == "None"
    assert "0 providers still counted from the old app's uncorrected flag" in out
    calls.clear()
    fo.scrape_profiles(delay=0, refresh_days=14)
    assert calls == []


def test_the_old_flag_gives_way_to_the_items_when_a_bare_visit_turns_out_uncorrected(
        tmp_path, monkeypatch):
    """Provider 733353's shape: the flag showed as 1 while the state listed more."""
    flagged = _on_flag(_bare(_all_itemized(_fresh(tmp_path, monkeypatch))))
    calls, entry = _setup(tmp_path, monkeypatch, cache={FID: flagged})
    monkeypatch.setattr(fo, "_parse_violation_blocks", lambda seg: [
        ("416.6(a)", "a", "Not Corrected", False), ("416.10(b)", "b", "Not Corrected", False),
        ("416.4(d)", "c", "Corrected", False)])
    fo.scrape_profiles(delay=0, refresh_days=14)
    e = entry()
    assert [i["status"] for i in _visit(e)["violations"]].count("Not Corrected") == 2
    assert e["open_basis"] == "derived_v2" and e["open_count"] == 2
    assert e["uncorrected"] == "416.10(b); 416.6(a)"


def test_the_old_flag_stands_while_any_page_is_unread_or_any_cited_visit_is_not_itemized(
        tmp_path, monkeypatch):
    base = _on_flag(_all_itemized(_fresh(tmp_path, monkeypatch)))

    def still_flagged(e):
        return e["uncorrected"] == "Yes" and e["open_count"] == 1 and e.get("open_basis") != "derived_v2"

    # A year page that fails.
    calls, entry = _setup(tmp_path, monkeypatch, cache={FID: copy.deepcopy(base)}, fail_years=(2024,))
    fo.scrape_profiles(delay=0, refresh_days=14)
    assert still_flagged(entry())
    # The state's error page in place of the current history.
    calls, entry = _setup(tmp_path, monkeypatch, cache={FID: copy.deepcopy(base)})
    real = fo._get_page
    monkeypatch.setattr(fo, "_get_page", lambda url, *a, **k: (
        "<html>An error occurred while processing your request</html>"
        if "GetInspectionHistory/" in url else real(url, *a, **k)))
    fo.scrape_profiles(delay=0, refresh_days=14)
    assert still_flagged(entry())
    # A cited visit the state does not itemize: it may be the uncorrected one.
    one_blind = copy.deepcopy(base)
    v = _visit(one_blind, "2024-03-13")
    v["violations"], v["not_itemized"] = [], True
    v.pop("status_checked", None)
    calls, entry = _setup(tmp_path, monkeypatch, cache={FID: one_blind})
    fo.scrape_profiles(delay=0, refresh_days=14)
    assert still_flagged(entry())
    # No budget for the bare row's checklist: it waits, and so does the flag.
    calls, entry = _setup(tmp_path, monkeypatch, cache={FID: _bare(base)})
    fo.scrape_profiles(delay=0, refresh_days=14, checklist_budget=0)
    assert still_flagged(entry())
