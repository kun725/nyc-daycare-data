"""Three ways a home-based page stopped matching the state, found 2026-12-24.

1. A checklist page with no grid ("Checklist items were not found for this
   inspection.") still prints the Summary of Violations. The parser sliced by
   Inspection ID, found none, and the visit was stored as "not itemized" for
   good. 25 of 25 sampled "not itemized" visits carried items at the state,
   5 of them with an item Not Corrected.
2. Complaint inspections are on the Complaint History page. None after
   2026-08-03 was captured, and the ones held were never read again: 736330
   showed 6 items uncorrected, the state said all Corrected.
3. Provider 259483: a visit with six uncorrected items that the state had
   taken down stayed on our page.

Offline on the 441669 fixtures (clock 2026-11-20) plus two pages read from the
state on 2026-12-24.
"""
import copy
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import fetch_ocfs as fo  # noqa: E402
import match_check as mc  # noqa: E402
from test_ocfs_prior_years import FID, _setup, fixture  # noqa: E402

TODAY = dt.date(2026, 11, 20)
NO_GRID = fixture("ocfs_checklist_no_grid_462723.html")
COMPLAINTS = fixture("ocfs_complaints_902225.html")
CMP_CHK = "183041059"
CITED = "2025-04-02"                    # the visit the checklist fixture itemizes
CITED_ID = "2025-I-NYCDOH-031273"


def _visit(e, date):
    return next(i for i in e["inspections"] if i["date"] == date)


def _fresh(tmp_path, monkeypatch):
    calls, entry = _setup(tmp_path, monkeypatch)
    fo.scrape_profiles(delay=0)
    return entry()


def _serve(monkeypatch, complaints=None, checklists=None, complaint_error=False):
    """Layer a complaint page and per-checklist pages over _setup's fake."""
    base = fo._get_page
    calls = []

    def get(url, *a, **k):
        calls.append(url)
        if "GetComplaintHistory" in url:
            if complaint_error:
                return "<html>An error occurred while processing your request</html>"
            if complaints is not None and "year=" not in url:
                return complaints
        if "InspectionCheckList" in url:
            for chk_id, page in (checklists or {}).items():
                if f"inspectionId={chk_id}&" in url:
                    return page
        return base(url, *a, **k)
    monkeypatch.setattr(fo, "_get_page", get)
    return calls


# ---- 1. the summary on a page with no grid --------------------------------

def test_a_page_with_no_grid_still_gives_its_summary_of_violations():
    seg = fo._checklist_segment(NO_GRID, "2026-I-NYCDOH-004684", "2026-03-11")
    assert fo._parse_violation_blocks(seg) == [(
        "416.4(b)(1)",
        "Evacuation drills must be conducted at least monthly during the hours of "
        "operation of the group family day care home.", "Corrected", False)]
    # Without the date the single date on the page is enough.
    assert fo._parse_violation_blocks(fo._checklist_segment(NO_GRID, "2026-I-NYCDOH-004684"))


def test_the_summary_is_refused_when_it_is_not_this_visits():
    assert fo._checklist_segment(NO_GRID, "2026-I-NYCDOH-004684", "2026-03-12") == ""
    two_dates = NO_GRID.replace("<bdi>03/11/2026</bdi>", "<bdi>03/11/2026</bdi>", 1).replace(
        "Date Cited\n </div>\n <div class=\"nys-grid-col\">\n <div class=\"nys-grid-row "
        "nys-flex-align-center nys-flex-justify-center\">\n <bdi>03/11/2026</bdi>",
        "Date Cited\n </div>\n <div class=\"nys-grid-col\">\n <div class=\"nys-grid-row "
        "nys-flex-align-center nys-flex-justify-center\">\n <bdi>03/11/2026</bdi></div></div>"
        "<div>Date Cited</div><div><bdi>01/05/2026</bdi>")
    assert "01/05/2026" in two_dates
    assert fo._checklist_segment(two_dates, "2026-I-NYCDOH-004684") == ""
    # A page WITH a grid for other visits never lends them to this one.
    grid = fixture(f"ocfs_checklist_{FID}_2025.html")
    assert fo._checklist_segment(grid, "2026-I-NOT-ON-THIS-PAGE", CITED) == ""


def test_a_row_stored_as_not_itemized_is_read_again_and_gets_its_items(
        tmp_path, monkeypatch, capsys):
    e0 = _fresh(tmp_path, monkeypatch)
    n = len(_visit(e0, CITED)["violations"])
    assert n >= 6
    old = copy.deepcopy(e0)
    v = _visit(old, CITED)
    v["violations"] = []
    v["not_itemized"] = True
    v.pop("status_checked", None)
    v.pop("itemize_checked", None)          # as the earlier crawler left it
    for i in old["inspections"]:            # the others were asked by this crawler
        if i is not v and i.get("not_itemized"):
            i["itemize_checked"] = "2026-11-19"
    assert fo._itemize_unchecked(old) and 2025 in fo._years_due(old, TODAY)
    calls, entry = _setup(tmp_path, monkeypatch, cache={FID: old})
    capsys.readouterr()
    fo.scrape_profiles(delay=0, refresh_days=14)        # jumps the window
    out = capsys.readouterr().out
    assert "stored as not itemized and never asked again: 1 providers" in out
    assert "not itemized: 1 held rows read again this run, 1 got their items" in out
    got = _visit(entry(), CITED)
    assert len(got["violations"]) == n and not got.get("not_itemized")
    assert got["status_checked"] == "2026-11-20"
    assert 2025 not in fo._years_due(entry(), TODAY)


def test_a_row_the_state_still_does_not_itemize_is_asked_once_then_monthly(tmp_path, monkeypatch):
    e0 = _fresh(tmp_path, monkeypatch)
    for i in e0["inspections"]:
        i.pop("itemize_checked", None)
    left = [i for i in e0["inspections"] if i.get("not_itemized")]
    assert left                              # the fixture itemizes one visit only
    clock = [TODAY]
    calls, entry = _setup(tmp_path, monkeypatch, cache={FID: e0}, clock=clock)
    fo.scrape_profiles(delay=0)
    e1 = entry()
    assert all(i["itemize_checked"] == "2026-11-20" and not i.get("violations")
               for i in e1["inspections"] if i.get("not_itemized"))
    assert not fo._itemize_unchecked(e1)
    calls.clear()
    clock[0] = dt.date(2026, 12, 4)          # two weeks on: not asked
    fo.scrape_profiles(delay=0)
    assert not [u for u in calls if "InspectionCheckList" in u]
    clock[0] = dt.date(2026, 12, 22)         # a month on: asked again
    fo.scrape_profiles(delay=0)
    assert [u for u in calls if "InspectionCheckList" in u]


# ---- 2. complaint inspections ----------------------------------------------

def test_the_complaint_page_parses_to_visits():
    assert fo._parse_complaint_visits(COMPLAINTS) == [
        {"date": "2026-01-09", "type": "Complaint (Substantiated)", "found": True,
         "chk_id": CMP_CHK}]
    assert fo._complaint_dates(COMPLAINTS) == {"2026-01-09"}
    assert fo._parse_complaint_visits("<div>This Program has no complaint history</div>") == []


def test_a_complaint_inspection_is_captured_once_with_the_states_items(
        tmp_path, monkeypatch, capsys):
    e0 = _fresh(tmp_path, monkeypatch)
    n0 = len(e0["inspections"])
    _setup(tmp_path, monkeypatch, cache={FID: e0})
    _serve(monkeypatch, complaints=COMPLAINTS, checklists={CMP_CHK: NO_GRID.replace(
        "03/11/2026", "01/09/2026")})
    capsys.readouterr()
    fo.scrape_profiles(delay=0)
    out = capsys.readouterr().out
    assert "complaint visits: 1 listed on the state's complaint pages read this run, 1 new here" in out
    import json
    e1 = json.load(open(fo.PROFILE_CACHE, encoding="utf-8"))[FID]
    c = _visit(e1, "2026-01-09")
    assert len(e1["inspections"]) == n0 + 1
    assert c["type"] == "Complaint (Substantiated)" and c["chk_id"] == CMP_CHK
    assert [(x["code"], x["status"]) for x in c["violations"]] == [("416.4(b)(1)", "Corrected")]
    assert e1["complaints"] == {"count": 1} and e1["complaints_read"] == "2026-11-20"
    fo.scrape_profiles(delay=0)                         # again: no second copy
    e2 = json.load(open(fo.PROFILE_CACHE, encoding="utf-8"))[FID]
    assert len(e2["inspections"]) == n0 + 1 and not any(i.get("gone") for i in e2["inspections"])


def test_a_held_complaint_visit_takes_the_states_status_and_words(tmp_path, monkeypatch, capsys):
    """736330 on 2026-12-24: held as 'Investigation Pending' with items
    uncorrected since the old app; the state said Substantiated, Corrected."""
    e0 = _fresh(tmp_path, monkeypatch)
    e0["inspections"].append({
        "date": "2026-01-09", "type": "Complaint (Investigation Pending)",
        "id": "2026-I-NYCDOH-017743", "result": "Violations Found", "had_violation": True,
        "violations": [{"code": "416.4(b)(1)", "desc": "x", "status": "Not Corrected"},
                       {"code": "416.8(a)", "desc": "y", "status": "Not Corrected"}]})
    e0.pop("complaints_read", None)
    assert len(fo._unchecked_open(e0)) == 1
    _setup(tmp_path, monkeypatch, cache={FID: e0})
    _serve(monkeypatch, complaints=COMPLAINTS, checklists={CMP_CHK: NO_GRID.replace(
        "03/11/2026", "01/09/2026")})
    capsys.readouterr()
    fo.scrape_profiles(delay=0, refresh_days=14)        # jumps the window
    out = capsys.readouterr().out
    assert "uncorrected items never read again: 1 providers" in out
    assert "status re-read: 1 held visits read again this run, 2 items no longer uncorrected" in out
    import json
    e1 = json.load(open(fo.PROFILE_CACHE, encoding="utf-8"))[FID]
    c = next(i for i in e1["inspections"] if i["id"] == "2026-I-NYCDOH-017743")
    assert c["type"] == "Complaint (Substantiated)" and c["chk_id"] == CMP_CHK
    assert [(x["code"], x["status"]) for x in c["violations"]] == [("416.4(b)(1)", "Corrected")]
    assert c["status_checked"] == "2026-11-20" and not c.get("gone")
    assert e1["open_count"] == 0
    assert sum(1 for i in e1["inspections"] if i["date"] == "2026-01-09") == 1


def test_no_budget_leaves_a_new_complaint_visit_waiting_then_fills_it(tmp_path, monkeypatch):
    import json
    e0 = _fresh(tmp_path, monkeypatch)
    _setup(tmp_path, monkeypatch, cache={FID: e0})
    _serve(monkeypatch, complaints=COMPLAINTS, checklists={CMP_CHK: NO_GRID.replace(
        "03/11/2026", "01/09/2026")})
    fo.scrape_profiles(delay=0, checklist_budget=0)
    c = _visit(json.load(open(fo.PROFILE_CACHE, encoding="utf-8"))[FID], "2026-01-09")
    assert c.get("details_pending") is True and not c["violations"]
    fo.scrape_profiles(delay=0)
    e2 = json.load(open(fo.PROFILE_CACHE, encoding="utf-8"))[FID]
    c = _visit(e2, "2026-01-09")
    assert len(c["violations"]) == 1 and not c.get("details_pending")
    assert sum(1 for i in e2["inspections"] if i["date"] == "2026-01-09") == 1


# ---- 3. a visit the state has taken down -----------------------------------

GONE = {"date": "2026-10-24", "type": "Monitoring", "id": "2026-I-NYCDOH-119568",
        "result": "Violations Found", "had_violation": True, "status_checked": "2026-11-01",
        "violations": [{"code": "416.3(a)", "desc": "x", "status": "Not Corrected"}]}


def _cache(tmp_path):
    import json
    return json.load(open(fo.PROFILE_CACHE, encoding="utf-8"))[FID]


def test_a_visit_on_neither_page_is_withdrawn_after_a_second_read_on_a_later_day(
        tmp_path, monkeypatch, capsys):
    e0 = _fresh(tmp_path, monkeypatch)
    n0 = len(e0["inspections"])
    e0["inspections"].append(copy.deepcopy(GONE))
    clock = [TODAY]
    _setup(tmp_path, monkeypatch, cache={FID: e0}, clock=clock)
    fo.scrape_profiles(delay=0)
    e1 = _cache(tmp_path)
    g = next(i for i in e1["inspections"] if i["id"] == GONE["id"])
    assert g["gone"] == {"first": "2026-11-20", "last": "2026-11-20", "reads": 1}
    assert e1["open_count"] == 1                        # one read proves nothing
    fo.scrape_profiles(delay=0)                         # same day: not a second read
    assert next(i for i in _cache(tmp_path)["inspections"]
                if i["id"] == GONE["id"])["gone"]["reads"] == 1
    clock[0] = dt.date(2026, 11, 21)
    capsys.readouterr()
    fo.scrape_profiles(delay=0, refresh_days=14)        # looked for again the next day
    out = capsys.readouterr().out
    assert "1 hold a visit the state did not list last time" in out
    assert "withdrawn by the state: 1 visits moved off this run" in out
    e2 = _cache(tmp_path)
    assert len(e2["inspections"]) == n0 and e2["open_count"] == 0
    assert [w["id"] for w in e2["withdrawn"]] == [GONE["id"]]   # kept, not published


def test_a_visit_seen_again_or_an_unreadable_page_withdraws_nothing(tmp_path, monkeypatch):
    e0 = _fresh(tmp_path, monkeypatch)
    # Seen again: a note from an earlier read is dropped.
    held = copy.deepcopy(e0)
    _visit(held, "2026-08-24")["gone"] = {"first": "2026-11-10", "last": "2026-11-10", "reads": 1}
    _setup(tmp_path, monkeypatch, cache={FID: held})
    fo.scrape_profiles(delay=0)
    assert not any(i.get("gone") for i in _cache(tmp_path)["inspections"])
    # The complaint page errors: nothing is noted, however many days pass.
    missing = copy.deepcopy(e0)
    missing["inspections"].append(copy.deepcopy(GONE))
    clock = [TODAY]
    _setup(tmp_path, monkeypatch, cache={FID: missing}, clock=clock)
    _serve(monkeypatch, complaint_error=True)
    for day in (20, 21, 22):
        clock[0] = dt.date(2026, 11, day)
        fo.scrape_profiles(delay=0)
    e = _cache(tmp_path)
    assert not any(i.get("gone") for i in e["inspections"]) and not e.get("withdrawn")
    # Earlier years and complaint visits the page still dates are never touched.
    assert fo._note_gone({"inspections": [
        {"id": "A", "date": "2025-03-01"},
        {"id": "B", "date": "2026-03-01", "type": "Complaint (Substantiated)"}]},
        "2026", set(), {"2026-03-01"}, TODAY) == (0, 0)


# ---- the daily match check --------------------------------------------------

def test_the_match_check_reads_the_complaint_page_too(tmp_path, monkeypatch):
    e = _fresh(tmp_path, monkeypatch)
    cmp_chk = NO_GRID.replace("03/11/2026", "01/09/2026")

    def get(url, *a, **k):
        if "GetInspectionHistory/" in url:
            return fixture(f"ocfs_history_{FID}_default.html")
        if "GetComplaintHistory" in url:
            return COMPLAINTS
        if f"inspectionId={CMP_CHK}&" in url:
            return cmp_chk
        if "InspectionCheckList" in url:
            return fixture(f"ocfs_checklist_{FID}_2025.html")
        raise AssertionError(url)

    # Not held: named as missing here.
    r = mc.compare(FID, e, TODAY, get, 0)
    assert [(d["kind"], d["visit"]) for d in r["diffs"]] == [
        ("visit_missing_here", "complaint 2026-01-09")]
    # Held with the state's items: a match, not "not at the state".
    held = copy.deepcopy(e)
    held["inspections"].append({
        "date": "2026-01-09", "type": "Complaint (Substantiated)", "id": "2026-I-NYCDOH-017743",
        "had_violation": True,
        "violations": [{"code": "416.4(b)(1)", "desc": "x", "status": "Corrected"}]})
    assert mc.compare(FID, held, TODAY, get, 0)["diffs"] == []
    # Held with a stale word: named.
    next(i for i in held["inspections"] if i["date"] == "2026-01-09")["violations"][0][
        "status"] = "Not Corrected"
    assert [d["kind"] for d in mc.compare(FID, held, TODAY, get, 0)["diffs"]] == ["status_differs"]
