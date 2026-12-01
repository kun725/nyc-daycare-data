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
