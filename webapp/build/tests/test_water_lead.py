"""Water-lead fetcher: a page without an answer must never erase one we hold.

2026-11-04/05: the city stopped answering GET detail.action?linkPK= with the
program's page and started answering HTTP 200 with an empty shell. The parser
returned (None, None), main() wrote it with a fresh timestamp, and 2,382
stored results became blanks in two days while every gate stayed green.

Fixtures are real pages captured 2026-12-01 (trimmed), one per outcome.
"""
import json
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import fetch_water_lead as wl  # noqa: E402

FX = os.path.join(HERE, "fixtures")


def page(name):
    with open(os.path.join(FX, name), encoding="utf-8") as fh:
        return fh.read()


TESTED = "water_lead_tested_DC2027.html"
ELEVATED = "water_lead_elevated_DC2324.html"
SCHOOL = "water_lead_school_based_no_result_DC1884.html"
SHELL = "water_lead_empty_shell_get_route.html"


# ── parsing ────────────────────────────────────────────────────────────────
def test_tested_not_elevated_page_reads_yes_no():
    assert wl.parse_water(page(TESTED)) == (True, False, True)


def test_elevated_page_reads_yes_yes():
    assert wl.parse_water(page(ELEVATED)) == (True, True, True)


def test_empty_shell_is_unreadable_not_untested():
    done, elev, readable = wl.parse_water(page(SHELL))
    assert (done, elev, readable) == (None, None, False)
    assert not wl.is_program_page(page(SHELL))


def test_shell_comment_block_is_never_parsed_as_content():
    # The shell keeps a commented-out table. Put an answer inside a comment
    # and it must still be unreadable.
    html = "<html><body><h2>Drinking Water Testing</h2><!-- Water Lead Test Done Yes --></body></html>"
    assert wl.parse_water(html) == (None, None, False)


def test_school_based_page_is_a_program_page_with_no_result():
    assert wl.parse_water(page(SCHOOL)) == (None, None, False)
    assert wl.is_program_page(page(SCHOOL))


def test_label_without_yes_or_no_is_unreadable():
    html = "<p>Water Lead Test Done</p><p>Water Lead Test Elevated</p><p>Performance History</p>"
    assert wl.parse_water(html) == (None, None, False)


def test_no_in_a_later_sentence_is_not_read_as_the_answer():
    # The old parser searched 80 characters for the substring "no", which
    # matches "Not", "Notice", "North"... Only the word right after the label counts.
    html = "<p>Water Lead Test Done</p><p>Pending. Notice sent to North campus.</p>"
    assert wl.parse_water(html) == (None, None, False)


# ── the write rule ─────────────────────────────────────────────────────────
NOW = "2026-12-01T00:00:00+00:00"


def held():
    return {"dcid": "DC1", "source": "DOHMH", "water_lead_test_done": True,
            "water_lead_elevated": True, "water_lead_updated": "2026-10-05T00:00:00+00:00"}


@pytest.mark.parametrize("outcome", [wl.UNREADABLE, wl.ERROR, wl.NO_RESULT])
def test_nothing_but_a_read_result_replaces_a_held_result(outcome):
    d = held()
    before = dict(d)
    assert wl.apply_result(d, None, None, outcome, NOW) is False
    assert d == before          # result AND timestamp untouched


def test_read_result_replaces_and_stamps():
    d = held()
    assert wl.apply_result(d, True, False, wl.READ, NOW) is True
    assert (d["water_lead_test_done"], d["water_lead_elevated"], d["water_lead_updated"]) == (True, False, NOW)


def test_no_result_stamps_only_a_record_holding_nothing():
    d = {"dcid": "DC2", "source": "DOHMH"}
    assert wl.apply_result(d, None, None, wl.NO_RESULT, NOW) is True
    assert d.get("water_lead_test_done") is None
    assert d["water_lead_no_result"] is True and d["water_lead_updated"] == NOW


def test_a_later_read_clears_the_no_result_flag():
    d = {"dcid": "DC2", "source": "DOHMH", "water_lead_no_result": True,
         "water_lead_updated": "2026-11-01T00:00:00+00:00"}
    wl.apply_result(d, True, False, wl.READ, NOW)
    assert "water_lead_no_result" not in d


# ── what is due ────────────────────────────────────────────────────────────
CUTOFF = "2026-11-01T00:00:00+00:00"        # 30 days before NOW
BLANK_CUTOFF = "2026-11-28T00:00:00+00:00"  # 3 days before NOW


def test_november_blank_is_due_again_after_three_days():
    blank = {"water_lead_test_done": None, "water_lead_updated": "2026-11-05T09:00:00+00:00"}
    assert wl.is_due(blank, False, CUTOFF, BLANK_CUTOFF)


def test_confirmed_no_result_waits_out_the_full_window():
    d = {"water_lead_test_done": None, "water_lead_no_result": True,
         "water_lead_updated": "2026-11-20T09:00:00+00:00"}
    assert not wl.is_due(d, False, CUTOFF, BLANK_CUTOFF)


def test_fresh_result_is_not_due_and_old_one_is():
    assert not wl.is_due({"water_lead_test_done": True,
                          "water_lead_updated": "2026-11-20T00:00:00+00:00"}, False, CUTOFF, BLANK_CUTOFF)
    assert wl.is_due({"water_lead_test_done": True,
                      "water_lead_updated": "2026-10-05T00:00:00+00:00"}, False, CUTOFF, BLANK_CUTOFF)
    assert wl.is_due({}, False, CUTOFF, BLANK_CUTOFF)


# ── main(), end to end on a temp directory ─────────────────────────────────
def _write(dirpath, n, **fields):
    for i in range(n):
        rec = {"dcid": f"DC{i}", "source": "DOHMH", **fields}
        with open(os.path.join(dirpath, f"c{i:03d}.json"), "w", encoding="utf-8") as fh:
            json.dump(rec, fh)


def _load_all(dirpath):
    return [json.load(open(os.path.join(dirpath, f), encoding="utf-8"))
            for f in sorted(os.listdir(dirpath))]


def test_route_change_replay_leaves_every_stored_result_untouched(tmp_path, monkeypatch, capsys):
    """The November incident, replayed: every page comes back as the shell."""
    _write(tmp_path, 60, water_lead_test_done=True, water_lead_elevated=False,
           water_lead_updated="2026-10-05T00:00:00+00:00")
    monkeypatch.setattr(wl, "FAC_DIR", str(tmp_path))
    before = _load_all(tmp_path)
    rc = wl.main([], fetch=lambda dcid: (None, None, wl.UNREADABLE), sleep=lambda s: None)
    assert rc == 3                                   # aborted, loudly
    assert _load_all(tmp_path) == before             # not one record changed
    assert "ABORT" in capsys.readouterr().out


def test_transport_outage_aborts_and_changes_nothing(tmp_path, monkeypatch):
    _write(tmp_path, 60, water_lead_test_done=True, water_lead_elevated=True,
           water_lead_updated="2026-10-05T00:00:00+00:00")
    monkeypatch.setattr(wl, "FAC_DIR", str(tmp_path))
    before = _load_all(tmp_path)
    assert wl.main([], fetch=lambda dcid: (None, None, wl.ERROR), sleep=lambda s: None) == 3
    assert _load_all(tmp_path) == before


def test_school_based_programs_do_not_trip_the_abort(tmp_path, monkeypatch):
    # 60 programs for which the city publishes no result: a normal run.
    _write(tmp_path, 60)
    monkeypatch.setattr(wl, "FAC_DIR", str(tmp_path))
    assert wl.main([], fetch=lambda dcid: (None, None, wl.NO_RESULT), sleep=lambda s: None) == 0
    assert all(r.get("water_lead_no_result") for r in _load_all(tmp_path))


def test_blanks_are_refilled_first_and_results_written(tmp_path, monkeypatch):
    _write(tmp_path, 5, water_lead_test_done=None, water_lead_elevated=None,
           water_lead_updated="2026-11-05T00:00:00+00:00")
    monkeypatch.setattr(wl, "FAC_DIR", str(tmp_path))
    assert wl.main([], fetch=lambda dcid: (True, dcid == "DC3", wl.READ), sleep=lambda s: None) == 0
    recs = _load_all(tmp_path)
    assert all(r["water_lead_test_done"] is True for r in recs)
    assert [r["water_lead_elevated"] for r in recs] == [False, False, False, True, False]


def test_fetch_one_posts_the_search_route_and_never_gets_detail(monkeypatch):
    """The GET route is the one that returns the shell. Pin the request shape."""
    seen = {}

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return page(TESTED).encode()

    class Opener:
        def open(self, req, timeout=None):
            seen["url"], seen["data"], seen["method"] = req.full_url, req.data, req.get_method()
            return Resp()

    assert wl.fetch_one("DC2027", opener=Opener()) == (True, False, wl.READ)
    assert seen["method"] == "POST"
    assert seen["url"].endswith("/ChildCare/search")
    assert b"searchBean.linkPK=DC2027" in seen["data"] and b"searchBean.redirect=wdetail" in seen["data"]
