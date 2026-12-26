"""The Pre-K directory sidecar is never replaced by a partial pull.

Measured on the built site, 2026-10-14 to 2026-12-01: programs carrying the
DOE's current-directory fields fell from 1,918 to 114 (10-28), 236 (11-03),
840 (11-06) and 165 (11-07). Each was a pull that stopped early, cleared the
500-site floor, and was written over the full directory.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import fetch_prek_myschools as ms  # noqa: E402


def test_first_ever_pull_is_always_written():
    assert ms.shrink_reason(600, 0, complete=False) is None


def test_incomplete_pull_never_replaces_a_sidecar():
    assert "incomplete" in ms.shrink_reason(2300, 2343, complete=False)


def test_the_measured_bad_days_are_refused():
    for bad in (114, 236, 840, 165):
        assert ms.shrink_reason(bad, 1918, complete=True), bad


def test_ordinary_drift_and_growth_are_written():
    assert ms.shrink_reason(1900, 1918, complete=True) is None     # -1%
    assert ms.shrink_reason(2510, 1918, complete=True) is None     # the 11-30 growth
    assert ms.shrink_reason(1727, 1918, complete=True) is None     # exactly 90%


def test_just_under_ninety_percent_is_refused():
    assert ms.shrink_reason(1726, 1918, complete=True)


def test_held_count_reads_the_sidecar_and_survives_a_broken_one(tmp_path):
    good = tmp_path / "ok.json"
    good.write_text(json.dumps({"sites": {"a": {}, "b": {}}}), encoding="utf-8")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert ms._held_site_count(str(good)) == 2
    assert ms._held_site_count(str(bad)) == 0
    assert ms._held_site_count(str(tmp_path / "missing.json")) == 0


# ── A smaller directory the DOE really published ────────────────────────────
# 2026-12-18 to 12-26: the DOE's own count fell to 1,836 + 3,482 rows (3,828
# unique sites against 7,285 held). 27 complete pulls in a row were refused and
# the sidecar stayed nine days old.

def test_first_sighting_of_a_smaller_directory_is_held_back_and_recorded():
    ok, pending, why = ms.confirm_shrink(None, 3828, 7285, True, "2026-12-26")
    assert ok is False
    assert pending == {"first_seen": "2026-12-26", "last_seen": "2026-12-26",
                       "sites": 3828, "held": 7285, "pulls": 1}
    assert "later day" in why


def test_a_second_pull_the_same_day_does_not_confirm():
    _, p1, _ = ms.confirm_shrink(None, 3828, 7285, True, "2026-12-26")
    ok, p2, _ = ms.confirm_shrink(p1, 3828, 7285, True, "2026-12-26")
    assert ok is False and p2["pulls"] == 2 and p2["first_seen"] == "2026-12-26"


def test_the_same_size_on_a_later_day_is_accepted():
    _, p1, _ = ms.confirm_shrink(None, 3828, 7285, True, "2026-12-26")
    ok, p2, why = ms.confirm_shrink(p1, 3830, 7285, True, "2026-12-27")   # within 2%
    assert ok is True and p2 is None and "2026-12-26" in why


def test_a_different_size_on_a_later_day_starts_over():
    _, p1, _ = ms.confirm_shrink(None, 3828, 7285, True, "2026-12-26")
    for other in (1200, 3700, 3960):                 # an early stop, -3.3%, +3.4%
        ok, p2, _ = ms.confirm_shrink(p1, other, 7285, True, "2026-12-27")
        assert ok is False, other
        assert p2["first_seen"] == "2026-12-27" and p2["sites"] == other


def test_a_pull_that_missed_the_api_count_neither_confirms_nor_resets():
    _, p1, _ = ms.confirm_shrink(None, 3828, 7285, True, "2026-12-26")
    ok, p2, _ = ms.confirm_shrink(p1, 3828, 7285, False, "2026-12-27")
    assert ok is False and p2 == p1
    ok, p3, _ = ms.confirm_shrink(None, 3828, 7285, False, "2026-12-27")
    assert ok is False and p3 is None


def test_a_sighting_against_another_held_copy_does_not_confirm():
    _, p1, _ = ms.confirm_shrink(None, 3828, 7285, True, "2026-12-26")
    ok, p2, _ = ms.confirm_shrink(p1, 3828, 9000, True, "2026-12-27")
    assert ok is False and p2["first_seen"] == "2026-12-27" and p2["held"] == 9000


def test_the_measured_bad_days_are_never_confirmed_by_a_different_bad_day():
    """10-28 to 11-07: 114, 236, 840, 165. No two within 2% of each other."""
    pending, day = None, 1
    for bad in (114, 236, 840, 165):
        ok, pending, _ = ms.confirm_shrink(pending, bad, 1918, True, f"2026-11-{day:02d}")
        assert ok is False, bad
        day += 1


def _run_main(monkeypatch, tmp_path, rows_by_tag, today, stated=True):
    out = tmp_path / "prek_myschools.json"
    monkeypatch.setattr(ms, "OUT", str(out))
    monkeypatch.setattr(ms, "PENDING", str(tmp_path / "prek_myschools_pending.json"))
    monkeypatch.setattr(ms, "SRC_DIR", str(tmp_path))
    monkeypatch.setattr(ms, "_utc_today", lambda: today)

    def fake(pid, tag):
        rows = [{"name": f"{tag} site {i}", "address": f"{i} main street", "dbn": None,
                 "process": tag, "year": "2026-27", "seats": None,
                 "admissions_open": False, "waitlist_open": False}
                for i in range(rows_by_tag[tag])]
        return rows, True, stated
    monkeypatch.setattr(ms, "fetch_process", fake)
    monkeypatch.setattr(ms, "mint_missing_prek", lambda sites: None)
    try:
        ms.main()
    except SystemExit as e:
        assert e.code == 0
    return out, tmp_path / "prek_myschools_pending.json"


def test_main_holds_a_smaller_directory_one_day_then_writes_it(monkeypatch, tmp_path, capsys):
    out, pending = _run_main(monkeypatch, tmp_path, {"prek": 2500, "3k": 4800}, "2026-12-17")
    assert len(json.loads(out.read_text(encoding="utf-8"))["sites"]) == 7300
    assert not pending.exists()

    out, pending = _run_main(monkeypatch, tmp_path, {"prek": 1836, "3k": 1992}, "2026-12-26")
    assert len(json.loads(out.read_text(encoding="utf-8"))["sites"]) == 7300   # kept
    assert json.loads(pending.read_text(encoding="utf-8"))["sites"] == 3828
    assert "KEEPING THE EXISTING SIDECAR" in capsys.readouterr().out

    out, pending = _run_main(monkeypatch, tmp_path, {"prek": 1836, "3k": 1992}, "2026-12-26")
    assert len(json.loads(out.read_text(encoding="utf-8"))["sites"]) == 7300   # same day

    out, pending = _run_main(monkeypatch, tmp_path, {"prek": 1836, "3k": 1992}, "2026-12-27")
    assert len(json.loads(out.read_text(encoding="utf-8"))["sites"]) == 3828   # written
    assert not pending.exists()
    assert "ACCEPTING A SMALLER DIRECTORY" in capsys.readouterr().out


def test_main_never_writes_a_smaller_directory_the_api_did_not_count(monkeypatch, tmp_path):
    out, _ = _run_main(monkeypatch, tmp_path, {"prek": 2500, "3k": 4800}, "2026-12-17")
    for day in ("2026-12-26", "2026-12-27", "2026-12-28"):
        out, pending = _run_main(monkeypatch, tmp_path, {"prek": 1836, "3k": 1992}, day,
                                 stated=False)
        assert len(json.loads(out.read_text(encoding="utf-8"))["sites"]) == 7300
        assert not pending.exists()


def test_main_clears_a_sighting_when_the_directory_comes_back(monkeypatch, tmp_path):
    _run_main(monkeypatch, tmp_path, {"prek": 2500, "3k": 4800}, "2026-12-17")
    _, pending = _run_main(monkeypatch, tmp_path, {"prek": 1836, "3k": 1992}, "2026-12-26")
    assert pending.exists()
    out, pending = _run_main(monkeypatch, tmp_path, {"prek": 2500, "3k": 4790}, "2026-12-27")
    assert not pending.exists()
    assert len(json.loads(out.read_text(encoding="utf-8"))["sites"]) == 7290
