"""The status tracker must record a change only when the state's page shows one.

Offline, on the real 441669 pages. The tracked visit is 2025-04-02, whose
checklist fixture has every item Corrected or Corrected on-Site; the clock is
2026-11-20, so the visit sits on the 2025 year page.
"""
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import fetch_ocfs as fo  # noqa: E402
import track_status as ts  # noqa: E402

FIX = os.path.join(os.path.dirname(__file__), "fixtures")
FID = "441669"
TODAY = dt.date(2026, 11, 20)


def fixture(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as fh:
        return fh.read()


def _get(blank=False, error_page=False, calls=None):
    def get(url, *a, **k):
        if calls is not None:
            calls.append(url)
        if "GetInspectionHistory?" in url:
            return fixture(f"ocfs_history_{FID}_{url.rsplit('year=', 1)[1]}.html")
        if "GetInspectionHistory/" in url:
            if error_page:
                return "<html><body>An error occurred while processing your request</body></html>"
            return fixture(f"ocfs_history_{FID}_default.html")
        if "InspectionCheckList" in url:
            return "<div>nothing itemized</div>" if blank else fixture(f"ocfs_checklist_{FID}_2025.html")
        raise AssertionError(url)
    return get


def _visit_2025():
    v = next(v for v in fo._parse_history_v2(fixture(f"ocfs_history_{FID}_2025.html"))
             if v["date"] == "2025-04-02")
    blocks = fo._parse_violation_blocks(
        fo._checklist_segment(fixture(f"ocfs_checklist_{FID}_2025.html"), v["id"]))
    assert len(blocks) >= 6
    return v, [b[0] for b in blocks]


def _state(page_ids=None):
    v, codes = _visit_2025()
    return {"visits": {f"{FID}|{v['id']}": {
        "fid": FID, "visit_id": v["id"], "date": "2025-04-02", "added": "2026-11-19",
        "items": {c: "Not Corrected" for c in codes},
        "page_ids": page_ids, "last_checked": "2026-11-19T20:00:00+00:00", "checks": 3}},
        "events": []}, codes


def test_a_status_change_is_logged_once_with_its_timing():
    state, codes = _state()
    c = ts.step(state, {}, TODAY, "2026-11-20T04:00:00+00:00", get=_get(), delay=0)
    assert c["read"] == 1 and c["failed"] == 0 and c["changes"] == len(set(codes))
    ev = [e for e in state["events"] if e["kind"] == "status"]
    assert {e["from"] for e in ev} == {"Not Corrected"}
    assert {e["to"] for e in ev} <= {"Corrected", "Corrected on-Site"}
    assert all(e["days_since_visit"] == 597 and not e["reversal"] and not e["baseline"]
               and e["prev_check"] == "2026-11-19T20:00:00+00:00" for e in ev)
    rec = next(iter(state["visits"].values()))
    assert rec["cleared_at"] == "2026-11-20" and rec["checks"] == 4

    # The same page again: nothing new to say.
    c = ts.step(state, {}, TODAY, "2026-11-20T12:00:00+00:00", get=_get(), delay=0)
    assert c["changes"] == 0 and len(state["events"]) == len(ev)
    assert "0 went back to uncorrected" in ts.summary(state)
    assert f"{len(ev)} items seen to clear" in ts.summary(state)


def test_an_unreadable_page_is_not_a_change():
    for kw in ({"blank": True}, {"error_page": True}):
        state, codes = _state()
        before = dict(next(iter(state["visits"].values()))["items"])
        c = ts.step(state, {}, TODAY, "2026-11-20T04:00:00+00:00", get=_get(**kw), delay=0)
        rec = next(iter(state["visits"].values()))
        assert c["failed"] == 1 and c["changes"] == 0
        assert rec["items"] == before and rec["checks"] == 3
        assert not [e for e in state["events"] if e["kind"] == "status"]


def test_a_new_visit_on_the_page_is_logged_and_tied_to_the_change():
    listed = [v["id"] for v in fo._parse_history_v2(fixture(f"ocfs_history_{FID}_default.html"))]
    state, codes = _state(page_ids=listed[1:])          # the newest one was not there before
    ts.step(state, {}, TODAY, "2026-11-20T04:00:00+00:00", get=_get(), delay=0)
    new = [e for e in state["events"] if e["kind"] == "new_visit"]
    assert [e["new_visit"] for e in new] == [listed[0]]
    assert all(e["new_visit_same_check"] == [listed[0]]
               for e in state["events"] if e["kind"] == "status")
    assert "in the\n" not in ts.summary(state)
    n = sum(1 for e in state["events"] if e["kind"] == "status")
    assert f"{n} items seen to clear (timed), {n} of them in the same read" in ts.summary(state)

    # First sight of the page (page_ids None) is a baseline, not an arrival.
    state, _ = _state(page_ids=None)
    ts.step(state, {}, TODAY, "2026-11-20T04:00:00+00:00", get=_get(), delay=0)
    assert not [e for e in state["events"] if e["kind"] == "new_visit"]


def test_a_settled_item_called_open_again_is_flagged():
    d = ts.diff_items({"a": "Corrected", "b": "Not Corrected", "c": "Corrected on-Site"},
                      {"a": "Not Corrected", "b": "Corrected", "c": "Corrected on-Site", "d": "Not Corrected"})
    assert d == [("a", "Corrected", "Not Corrected", True),
                 ("b", "Not Corrected", "Corrected", False),
                 ("d", None, "Not Corrected", False)]


def test_the_first_read_after_joining_is_marked_baseline_and_left_out_of_timing():
    state, codes = _state()
    next(iter(state["visits"].values())).update(checks=0, last_checked=None)
    ts.step(state, {}, TODAY, "2026-11-20T04:00:00+00:00", get=_get(), delay=0)
    assert all(e["baseline"] for e in state["events"] if e["kind"] == "status")
    assert "0 items seen to clear" in ts.summary(state)


def test_the_panel_takes_recent_newest_visits_with_an_open_item_up_to_its_size():
    def prov(date, status, vid):
        return {"inspections": [
            {"id": vid, "date": date, "violations": [{"code": "416.14(c)", "status": status}]},
            {"id": vid + "-old", "date": "2026-01-05",
             "violations": [{"code": "416.3(h)", "status": "Not Corrected"}]}]}
    cache = {"1": prov("2026-11-10", "Not Corrected", "A"),      # joins
             "2": prov("2026-11-12", "Corrected", "B"),          # newest visit settled
             "3": prov("2026-08-01", "Not Corrected", "C"),      # too old
             "4": prov("2026-11-18", "Not Corrected", "D")}      # joins, newest first
    state = {"visits": {}, "events": []}
    assert ts.pick_entrants(cache, state, TODAY) == ["4|D", "1|A"]
    assert ts.pick_entrants(cache, state, TODAY) == []           # already on the panel
    big = {str(i): prov("2026-11-15", "Not Corrected", f"V{i}") for i in range(100, 160)}
    state = {"visits": {}, "events": []}
    assert len(ts.pick_entrants(big, state, TODAY)) == ts.PANEL_SIZE


def test_a_cleared_visit_stays_for_the_reversal_watch_then_retires():
    state, _ = _state()
    ts.step(state, {}, TODAY, "x", get=_get(), delay=0)
    rec = next(iter(state["visits"].values()))
    assert not rec.get("retired")
    later = TODAY + dt.timedelta(days=ts.KEEP_DAYS + 1)
    calls = []
    ts.step(state, {}, later, "y", get=_get(calls=calls), delay=0)
    assert rec["retired"] == later.isoformat()
    calls.clear()
    ts.step(state, {}, later, "z", get=_get(calls=calls), delay=0)
    assert calls == []                                           # retired visits are not read


def test_capture_runs_the_tracker_after_the_profile_crawl():
    src = open(os.path.join(os.path.dirname(__file__), "..", "capture.py"), encoding="utf-8").read()
    assert src.index('"--profiles"') < src.index("track_status.py")
    assert os.path.dirname(ts.TRACK).replace("\\", "/").endswith("data/processed")   # the committed folder
