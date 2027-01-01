"""Earlier years of a home-based provider's history must be captured.

2026-11-20: GetInspectionHistory/{id} with no year returns the current calendar
year only. The crawler read just that page, so 2,885 of 7,626 providers with
any visit held none before 2026. Provider 441669 is the worked example: the
default page lists 5 visits (all 2026); the 2025 page lists 5 more and the 2024
page 6 more, six of those eleven with violations found. Fixtures are those real
pages, saved 2026-11-20.

Everything here runs offline with the clock pinned to 2026-11-20.
"""
import datetime as dt
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import fetch_ocfs as fo  # noqa: E402

FIX = os.path.join(os.path.dirname(__file__), "fixtures")
FID = "441669"


def fixture(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as fh:
        return fh.read()


def _setup(tmp_path, monkeypatch, cache=None, fail_years=(), blank_checklist=False,
           garbage_years=(), empty_years=(), clock=None, opened="2018-05-01"):
    clock = clock or [dt.date(2026, 11, 20)]
    (tmp_path / "reg.json").write_text(
        json.dumps({"a": {"facility_id": FID, "program_type": "GFDC",
                          "opened_date": opened}}), encoding="utf-8")
    (tmp_path / "cache.json").write_text(json.dumps(cache or {}), encoding="utf-8")
    monkeypatch.setattr(fo, "OUT", str(tmp_path / "reg.json"))
    monkeypatch.setattr(fo, "PROFILE_CACHE", str(tmp_path / "cache.json"))
    monkeypatch.setattr(fo, "_today", lambda: clock[0])
    calls = []

    def fake_get(url, *a, **k):
        calls.append(url)
        if "GetProgramInfo" in url:
            return "<td>Program Status:</td><td>Open</td><td>.</td>"
        if "GetInspectionHistory?" in url:
            year = int(url.rsplit("year=", 1)[1])
            if year in fail_years:
                raise OSError("timed out")
            if year in garbage_years:
                return "<html><body>Service temporarily unavailable</body></html>"
            name = f"ocfs_history_{FID}_{year}.html"
            if year in empty_years or not os.path.exists(os.path.join(FIX, name)):
                # The state's real answer for a year with nothing in it.
                return fixture("ocfs_history_empty_year.html")
            return fixture(name)
        if "GetInspectionHistory/" in url:
            return fixture(f"ocfs_history_{FID}_default.html")
        if "InspectionCheckList" in url:
            if blank_checklist:
                return "<div>nothing itemized</div>"
            return fixture(f"ocfs_checklist_{FID}_2025.html")
        if "GetComplaintHistory" in url:
            return "<div>This Program has no complaint history to view</div>"
        return "<div>Prices/Rates data is not available.</div>"
    monkeypatch.setattr(fo, "_get_page", fake_get)

    def entry():
        return json.loads((tmp_path / "cache.json").read_text(encoding="utf-8"))[FID]
    return calls, entry


def test_years_due_reads_a_past_year_once_and_the_year_just_ended_until_mid_february():
    nov = dt.date(2026, 11, 20)
    held = {"inspections": [{"date": f"{y}-03-01"} for y in (2026, 2025, 2024, 2023)]}
    assert fo._years_due({}, nov) == [2025, 2024, 2023]
    assert fo._years_due(dict(held, hist_years={"2025": "2026-11-20", "2024": "2026-11-20"}),
                         nov) == [2023]
    done = dict(held, hist_years={"2025": "2026-11-20", "2024": "2026-11-20",
                                  "2023": "2026-11-20"})
    assert fo._years_due(done, nov) == []
    # January: 2026 has just ended and must be re-read. Reading it in January
    # does not settle it; reading it after Feb 15 does.
    assert fo._years_due(done, dt.date(2027, 1, 10)) == [2026]
    early = dict(held, hist_years=dict(done["hist_years"], **{"2026": "2027-01-10"}))
    assert fo._years_due(early, dt.date(2027, 2, 1)) == [2026]
    late = dict(held, hist_years=dict(done["hist_years"], **{"2026": "2027-02-20"}))
    assert fo._years_due(late, dt.date(2027, 3, 1)) == []


def test_the_default_page_alone_misses_2025_and_2024():
    default = fo._parse_history_v2(fixture(f"ocfs_history_{FID}_default.html"))
    assert {v["date"][:4] for v in default} == {"2026"} and len(default) == 5
    y25 = [v for v in fo._parse_history_v2(fixture(f"ocfs_history_{FID}_2025.html"))
           if v["date"] < "2026"]
    y24 = [v for v in fo._parse_history_v2(fixture(f"ocfs_history_{FID}_2024.html"))
           if v["date"] < "2026"]
    assert len(y25) == 5 and len(y24) == 6
    assert sum(v["found"] for v in y25 + y24) == 6


def test_crawl_fills_prior_years_once_with_the_state_status_words(tmp_path, monkeypatch, capsys):
    calls, entry = _setup(tmp_path, monkeypatch)
    assert fo.scrape_profiles(delay=0) == 1
    e = entry()
    ids = [i["id"] for i in e["inspections"]]
    assert len(ids) == len(set(ids)) == 16      # 5 + 5 + 6; the repeated newest visit once
    by_year = {}
    for i in e["inspections"]:
        by_year[i["date"][:4]] = by_year.get(i["date"][:4], 0) + 1
    assert by_year == {"2026": 5, "2025": 5, "2024": 6}
    assert e["hist_years"] == {"2025": "2026-11-20", "2024": "2026-11-20", "2023": "2026-11-20"}
    apr = next(i for i in e["inspections"] if i["date"] == "2025-04-02")
    assert apr["had_violation"] and len(apr["violations"]) >= 6
    assert {v["status"] for v in apr["violations"]} <= {"Corrected", "Corrected on-Site"}
    assert "1 of 1 providers hold all 3 prior years" in capsys.readouterr().out

    # 2025 and 2024 came back with visits, so they are settled. 2023 came back
    # empty: one empty read is not proof, so only that page is asked for again.
    assert e["hist_empty"] == {"2023": 1}
    calls.clear()
    fo.scrape_profiles(delay=0)
    assert [u.rsplit("year=", 1)[1] for u in calls if "GetInspectionHistory?" in u] == ["2023"]
    assert len(entry()["inspections"]) == 16
    assert entry()["hist_empty"] == {"2023": 1}      # the same day does not count twice


def test_an_empty_year_is_settled_only_by_a_second_empty_read_on_a_later_day(tmp_path, monkeypatch):
    clock = [dt.date(2026, 11, 20)]
    calls, entry = _setup(tmp_path, monkeypatch, clock=clock)
    fo.scrape_profiles(delay=0)
    clock[0] = dt.date(2026, 11, 28)
    calls.clear()
    fo.scrape_profiles(delay=0)
    assert [u.rsplit("year=", 1)[1] for u in calls if "GetInspectionHistory?" in u] == ["2023"]
    assert entry()["hist_empty"] == {"2023": 2}
    clock[0] = dt.date(2026, 12, 12)
    calls.clear()
    fo.scrape_profiles(delay=0)
    assert not [u for u in calls if "year=" in u]


def test_a_year_stamped_read_with_nothing_in_it_is_read_again_and_fills(tmp_path, monkeypatch):
    """The 2026-11-23 hole: the state answered "nothing" for 2025 and 2024, we
    stamped both years as read, and days later its pages listed the visits."""
    clock = [dt.date(2026, 11, 23)]
    _, entry = _setup(tmp_path, monkeypatch, clock=clock, empty_years=(2025, 2024))
    fo.scrape_profiles(delay=0)
    e = entry()
    assert {i["date"][:4] for i in e["inspections"]} == {"2026"}
    assert set(e["hist_years"]) == {"2025", "2024", "2023"}
    assert fo._years_due(e, clock[0]) == [2025, 2024, 2023]
    # An entry written by the old crawler has the stamps and no count at all.
    legacy = dict(e)
    legacy.pop("hist_empty")
    assert fo._years_due(legacy, clock[0]) == [2025, 2024, 2023]

    clock[0] = dt.date(2026, 11, 29)
    _, entry = _setup(tmp_path, monkeypatch, clock=clock, cache={FID: legacy})
    fo.scrape_profiles(delay=0)
    e = entry()
    by_year = {}
    for i in e["inspections"]:
        by_year[i["date"][:4]] = by_year.get(i["date"][:4], 0) + 1
    assert by_year == {"2026": 5, "2025": 5, "2024": 6}
    assert e["hist_empty"] == {"2023": 2}            # the legacy read counted once
    assert fo._years_due(e, clock[0]) == []


def test_a_page_with_neither_visits_nor_the_no_history_sentence_is_a_failed_read(
        tmp_path, monkeypatch, capsys):
    _, entry = _setup(tmp_path, monkeypatch, garbage_years=(2024,))
    assert fo.scrape_profiles(delay=0) == 1
    e = entry()
    assert "2024" not in e["hist_years"] and "2024" not in e.get("hist_empty", {})
    assert "2 year pages read, 1 failed" in capsys.readouterr().out
    assert fo.NO_HISTORY_MARK in fixture("ocfs_history_empty_year.html").lower()
    assert fo._parse_history_v2(fixture("ocfs_history_empty_year.html")) == []


def test_a_blank_recent_year_on_one_read_jumps_the_refresh_window(tmp_path, monkeypatch, capsys):
    day = dt.date(2026, 11, 29)
    fresh = "2026-11-24T10:00:00+00:00"            # well inside a 14-day window
    stamps = {"2025": "2026-11-23", "2024": "2026-11-23", "2023": "2026-11-23"}
    blank = {"inspections": [{"date": "2026-06-11", "id": "x1"}], "hist_years": stamps,
             "fetched_at": fresh}
    rec = {"opened_date": "2020-03-01"}
    assert fo._suspect_empty(blank, rec, day)
    # Not suspect: opened after the blank years, already confirmed, or holding visits.
    assert not fo._suspect_empty(blank, {"opened_date": "2026-02-01"}, day)
    assert not fo._suspect_empty(dict(blank, hist_empty={"2025": 2, "2024": 2}), rec, day)
    held = dict(blank, inspections=[{"date": "2025-05-30"}, {"date": "2024-10-29"}])
    assert not fo._suspect_empty(held, rec, day)
    assert not fo._suspect_empty({}, rec, day) and not fo._suspect_empty(blank, {}, day)
    # A provider whose state pages error every time is retried every few days,
    # not on every run.
    assert not fo._suspect_empty(dict(blank, fetched_at="2026-11-27T10:00:00+00:00"), rec, day)
    errored = {"inspections": [], "history_unreadable": "2026-11-24", "fetched_at": fresh}
    assert fo._suspect_empty(errored, {}, day)
    assert not fo._suspect_empty(dict(errored, fetched_at="2026-11-28T10:00:00+00:00"), {}, day)

    clock = [day]
    calls, entry = _setup(tmp_path, monkeypatch, clock=clock, cache={FID: blank},
                          opened="2020-03-01")
    assert fo.scrape_profiles(delay=0, refresh_days=14) == 1
    assert "1 hold a blank recent year" in capsys.readouterr().out
    assert {i["date"][:4] for i in entry()["inspections"]} >= {"2025", "2024"}
    # Filled and stamped: the next run leaves it to the normal window.
    calls.clear()
    assert fo.scrape_profiles(delay=0, refresh_days=14) == 0
    assert not calls


def test_an_old_visit_never_gets_a_derived_not_corrected(tmp_path, monkeypatch):
    """With no labeled status blocks, the grid fallback would mark a 2024
    citation Not Corrected and the site would call it open today."""
    _, entry = _setup(tmp_path, monkeypatch, blank_checklist=True)
    fo.scrape_profiles(delay=0)
    e = entry()
    old = [i for i in e["inspections"] if i["date"] < "2026" and i["had_violation"]]
    assert len(old) == 6
    assert all(i["violations"] == [] and i.get("not_itemized") for i in old)
    assert e["open_count"] == 0


def test_no_checklist_budget_leaves_the_year_due_and_the_next_crawl_fills_it(tmp_path, monkeypatch):
    _, entry = _setup(tmp_path, monkeypatch)
    fo.scrape_profiles(delay=0, checklist_budget=0)
    e = entry()
    assert sum(1 for i in e["inspections"]
               if i.get("details_pending") and i["date"] < "2026") == 6
    assert "2025" not in e["hist_years"] and "2024" not in e["hist_years"]
    assert e["hist_years"].get("2023") == "2026-11-20"      # nothing cited, so settled
    fo.scrape_profiles(delay=0)
    e = entry()
    assert len(e["inspections"]) == 16
    assert not [i for i in e["inspections"] if i.get("details_pending")]
    assert set(e["hist_years"]) == {"2025", "2024", "2023"}


def test_a_failed_year_page_does_not_fail_the_provider_and_stays_due(tmp_path, monkeypatch, capsys):
    _, entry = _setup(tmp_path, monkeypatch, fail_years=(2024,))
    assert fo.scrape_profiles(delay=0) == 1
    e = entry()
    assert "2024" not in e["hist_years"] and "2025" in e["hist_years"]
    assert {i["date"][:4] for i in e["inspections"]} == {"2026", "2025"}
    assert "2 year pages read, 1 failed" in capsys.readouterr().out


def test_mass_failure_of_year_pages_is_loud(tmp_path, monkeypatch, capsys):
    reg = {str(i): {"facility_id": str(1000 + i), "program_type": "FDC"} for i in range(8)}
    (tmp_path / "reg.json").write_text(json.dumps(reg), encoding="utf-8")
    (tmp_path / "cache.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(fo, "OUT", str(tmp_path / "reg.json"))
    monkeypatch.setattr(fo, "PROFILE_CACHE", str(tmp_path / "cache.json"))
    monkeypatch.setattr(fo, "_today", lambda: dt.date(2026, 11, 20))

    def fake_get(url, *a, **k):
        if "year=" in url:
            raise OSError("blocked")
        if "GetProgramInfo" in url:
            return "<td>Program Status:</td><td>Open</td><td>.</td>"
        return "<div>none</div>"
    monkeypatch.setattr(fo, "_get_page", fake_get)
    with pytest.raises(SystemExit) as ex:
        fo.scrape_profiles(delay=0)
    assert ex.value.code == 3
    assert "OCFS per-year history failing" in capsys.readouterr().out


def test_the_states_error_page_is_not_read_as_never_inspected(tmp_path, monkeypatch, capsys):
    """Provider 72070, 2026-11-29: every request is answered by the state's own
    /Home/Error page. That is neither a visit list nor "no inspection history"."""
    (tmp_path / "reg.json").write_text(
        json.dumps({"a": {"facility_id": FID, "program_type": "GFDC"}}), encoding="utf-8")
    held = {"inspections": [{"date": "2026-03-01", "id": "keep-me", "violations": []}]}
    (tmp_path / "cache.json").write_text(json.dumps({FID: held}), encoding="utf-8")
    monkeypatch.setattr(fo, "OUT", str(tmp_path / "reg.json"))
    monkeypatch.setattr(fo, "PROFILE_CACHE", str(tmp_path / "cache.json"))
    monkeypatch.setattr(fo, "_today", lambda: dt.date(2026, 11, 29))
    err = "<h1>Error</h1><p>An error occurred while processing your request.</p>"
    monkeypatch.setattr(fo, "_get_page", lambda url, *a, **k: err)
    assert fo.scrape_profiles(delay=0) == 1
    e = json.loads((tmp_path / "cache.json").read_text(encoding="utf-8"))[FID]
    assert e["history_unreadable"] == "2026-11-29"
    assert [i["id"] for i in e["inspections"]] == ["keep-me"]     # nothing dropped
    assert not e.get("hist_years")                                # no year stamped as read
    out = capsys.readouterr().out
    assert "0 year pages read, 3 failed" in out
    assert "1 providers' state history page did not load" in out


def test_a_day_of_error_pages_stops_the_crawl_loudly(tmp_path, monkeypatch, capsys):
    reg = {str(i): {"facility_id": str(2000 + i), "program_type": "FDC"} for i in range(24)}
    stamps = {"2025": "2026-03-01", "2024": "2026-03-01", "2023": "2026-03-01"}
    cache = {str(2000 + i): {"inspections": [{"date": f"{y}-03-01", "id": f"{i}-{y}"}
                                             for y in (2026, 2025, 2024, 2023)],
                             "hist_years": stamps} for i in range(24)}
    (tmp_path / "reg.json").write_text(json.dumps(reg), encoding="utf-8")
    (tmp_path / "cache.json").write_text(json.dumps(cache), encoding="utf-8")
    monkeypatch.setattr(fo, "OUT", str(tmp_path / "reg.json"))
    monkeypatch.setattr(fo, "PROFILE_CACHE", str(tmp_path / "cache.json"))
    # Pinned: the fixture's visits and year stamps describe late 2026. On the real
    # clock this failed from 2027-01-01, when 2026 became an unread prior year and
    # the crawl stopped on the per-year check first (same exit 3, another message).
    monkeypatch.setattr(fo, "_today", lambda: dt.date(2026, 12, 1))
    monkeypatch.setattr(fo, "_get_page", lambda url, *a, **k:
                        "<p>An error occurred while processing your request.</p>")
    with pytest.raises(SystemExit) as ex:
        fo.scrape_profiles(delay=0)
    assert ex.value.code == 3
    assert "OCFS history pages erroring" in capsys.readouterr().out

