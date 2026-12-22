"""The daily match check must call a difference a difference, a match a match,
and an unreadable page neither.

Offline on the real 441669 pages, clock 2026-11-20. A fresh crawl of those
pages is, by construction, a copy that matches them.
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
CITED_2026 = "2026-04-20"


def _get(error_page=False):
    def get(url, *a, **k):
        if "GetInspectionHistory/" in url:
            if error_page:
                return "<html>An error occurred while processing your request</html>"
            return fixture(f"ocfs_history_{FID}_default.html")
        if "InspectionCheckList" in url:
            return fixture(f"ocfs_checklist_{FID}_2025.html")
        raise AssertionError(url)
    return get


def _copy(tmp_path, monkeypatch):
    calls, entry = _setup(tmp_path, monkeypatch)
    fo.scrape_profiles(delay=0)
    return entry()


def _kinds(r):
    return [d["kind"] for d in r["diffs"]]


def test_a_fresh_copy_matches_and_an_error_page_is_neither(tmp_path, monkeypatch):
    e = _copy(tmp_path, monkeypatch)
    r = mc.compare(FID, e, TODAY, _get(), 0)
    assert r["diffs"] == [] and r["visits"] == 5
    assert mc.compare(FID, e, TODAY, _get(error_page=True), 0) is None


def test_each_kind_of_difference_is_named(tmp_path, monkeypatch):
    e = _copy(tmp_path, monkeypatch)

    gone = copy.deepcopy(e)
    gone["inspections"] = [i for i in gone["inspections"] if i["date"] != "2026-08-24"]
    assert _kinds(mc.compare(FID, gone, TODAY, _get(), 0)) == ["visit_missing_here"]

    extra = copy.deepcopy(e)
    extra["inspections"].append({"date": "2026-10-01", "id": "2026-I-NOT-THERE", "had_violation": False})
    assert _kinds(mc.compare(FID, extra, TODAY, _get(), 0)) == ["visit_not_at_state"]

    flipped = copy.deepcopy(e)
    next(i for i in flipped["inspections"] if i["date"] == "2026-08-24")["had_violation"] = True
    assert _kinds(mc.compare(FID, flipped, TODAY, _get(), 0)) == ["result_differs"]

    # A visit from an earlier year is outside this check (the default page
    # lists the current year only): removing it is not reported here.
    older = copy.deepcopy(e)
    older["inspections"] = [i for i in older["inspections"] if not i["date"].startswith("2024")]
    assert mc.compare(FID, older, TODAY, _get(), 0)["diffs"] == []


def test_items_and_status_words_are_compared_for_cited_visits(tmp_path, monkeypatch):
    e = _copy(tmp_path, monkeypatch)
    state_says = [("416.14(c)", "x", "Corrected", False), ("416.14(m)", "y", "Not Corrected", False),
                  ("416.14(m)", "y", "Corrected", True)]
    monkeypatch.setattr(fo, "_parse_violation_blocks", lambda seg: state_says)
    v = next(i for i in e["inspections"] if i["date"] == CITED_2026)
    v.pop("not_itemized", None)

    v["violations"] = [{"code": "416.14(c)", "status": "Corrected"},
                       {"code": "416.14(m)", "status": "Not Corrected"},
                       {"code": "416.14(m)", "status": "Corrected on-Site"}]
    same = [d for d in mc.compare(FID, e, TODAY, _get(), 0)["diffs"] if d["date"] == CITED_2026]
    assert same == []                                   # the same code twice is handled

    v["violations"][0]["status"] = "Not Corrected"      # the Little Angels case
    d = [d for d in mc.compare(FID, e, TODAY, _get(), 0)["diffs"] if d["date"] == CITED_2026]
    assert d == [{"kind": "status_differs", "visit": v["id"], "date": CITED_2026,
                  "code": "416.14(c)", "ours": "Not Corrected", "state": "Corrected"}]

    v["violations"][0]["status"] = "Corrected on-Site"  # both fixed: wording, not a fault
    d = [d for d in mc.compare(FID, e, TODAY, _get(), 0)["diffs"] if d["date"] == CITED_2026]
    assert d == [{"kind": "wording_differs", "visit": v["id"], "date": CITED_2026,
                  "code": "416.14(c)", "ours": "Corrected on-Site", "state": "Corrected"}]

    v["violations"] = []                                # a bare row: the state lists three
    d = [d for d in mc.compare(FID, e, TODAY, _get(), 0)["diffs"] if d["date"] == CITED_2026]
    assert d == [{"kind": "items_differ", "visit": v["id"], "date": CITED_2026, "ours": 0, "state": 3}]


def test_one_day_one_run_with_a_stable_sample_and_a_plain_line(tmp_path, monkeypatch):
    e = _copy(tmp_path, monkeypatch)
    e["fetched_at"] = "2026-11-10T03:00:00+00:00"
    cache = {FID: e, "999": {"inspections": []}}        # 999 was never crawled: not sampled
    state = {"days": {"2026-09-01": {"old": True}}}
    day = mc.run_day(state, cache, [FID, "999"], TODAY, get=_get(), delay=0)
    assert (day["sampled"], day["readable"], day["match"], day["differ"]) == (1, 1, 1, 0)
    assert "2026-09-01" not in state["days"]            # older than KEEP_DAYS
    assert mc.run_day(state, cache, [FID, "999"], TODAY, get=_get(), delay=0) is None
    text = mc.line("2026-11-20", day)
    assert ("1 providers sampled, 1 readable, 1 match the state, 0 differ (none), "
            "0 differ only in the wording of a fixed item;") in text
    old = {k: v for k, v in day.items() if not k.startswith("wording_only")}
    assert "0 differ (none), 0 differ only" in mc.line("2026-12-22", old)   # stored before the split

    state = {"days": {}}
    day = mc.run_day(state, cache, [FID], TODAY, get=_get(error_page=True), delay=0)
    assert (day["readable"], day["unreadable"], day["match"], day["differ"]) == (0, 1, 0, 0)

    fids = [str(i) for i in range(1000)]
    full = {f: {"fetched_at": "x"} for f in fids}
    a, b = mc.pick(fids, full, TODAY), mc.pick(fids, full, TODAY)
    assert a == b and len(a) == mc.SAMPLE
    assert mc.pick(fids, full, TODAY + dt.timedelta(days=1)) != a


def test_an_open_item_under_a_later_clean_inspection_is_counted():
    def prov(*visits):
        return {"inspections": [
            {"date": d, "had_violation": bool(st),
             "violations": [{"code": "416.14(c)", "status": st}] if st else []} for d, st in visits]}
    cache = {"a": prov(("2026-08-06", "Not Corrected"), ("2026-12-18", None)),     # the case
             "b": prov(("2026-12-18", "Not Corrected"), ("2026-08-06", None)),     # clean came first
             "c": prov(("2026-08-06", "Corrected"), ("2026-12-18", None)),
             "d": prov(("2026-08-06", "Not Corrected"))}
    assert mc.open_under_later_clean(cache, ["a", "b", "c", "d"]) == 1


def test_capture_runs_the_check_after_the_crawl_and_it_cannot_fail_a_capture():
    src = open(os.path.join(os.path.dirname(__file__), "..", "capture.py"), encoding="utf-8").read()
    call = 'os.path.join(HERE, "match_check.py")'
    assert src.index('"--profiles"') < src.index(call)
    after = src[src.index(call):]
    assert after[:after.index("\n")].rstrip().endswith("required=False)")
    assert os.path.dirname(mc.OUT).replace("\\", "/").endswith("data/processed")


def test_wording_only_is_counted_apart_and_never_as_a_difference(tmp_path, monkeypatch):
    """A provider whose only differences are "Corrected" against "Corrected
    on-Site" is not a match and not a fault; one real difference beside the
    wording makes it a fault."""
    e = _copy(tmp_path, monkeypatch)
    e["fetched_at"] = "2026-11-10T03:00:00+00:00"
    monkeypatch.setattr(fo, "_parse_violation_blocks", lambda seg: [
        ("416.14(c)", "x", "Corrected", True), ("416.14(m)", "y", "Corrected", False)])
    cited = [i for i in e["inspections"] if i["date"].startswith("2026") and i.get("had_violation")]
    assert cited                                         # every cited visit reads the same way
    for i in cited:
        i.pop("not_itemized", None)
        i["violations"] = [{"code": "416.14(c)", "status": "Corrected on-Site"},
                           {"code": "416.14(m)", "status": "Corrected"}]
    v = next(i for i in cited if i["date"] == CITED_2026)
    v["violations"][0]["status"] = "Corrected"           # the 400777 case
    day = mc.run_day({"days": {}}, {FID: e}, [FID], TODAY, get=_get(), delay=0)
    assert (day["match"], day["differ"], day["wording_only"]) == (0, 0, 1)
    assert day["differing"] == [] and day["wording_only_list"][0]["fid"] == FID
    assert day["kinds"] == {"wording_differs": 1}
    assert "0 differ (1 wording_differs), 1 differ only in the wording" in mc.line("d", day)

    v["violations"][1]["status"] = "Not Corrected"       # a real one beside it
    day = mc.run_day({"days": {}}, {FID: e}, [FID], TODAY, get=_get(), delay=0)
    assert (day["match"], day["differ"], day["wording_only"]) == (0, 1, 0)
    assert day["kinds"] == {"status_differs": 1, "wording_differs": 1}

    for a, b in (("Not Corrected", "Corrected"), ("Corrected", "Not Corrected"),
                 ("Program Closed", "Corrected"), ("Corrected", "Program Closed")):
        assert not (a in mc.FIXED_WORDS and b in mc.FIXED_WORDS)
