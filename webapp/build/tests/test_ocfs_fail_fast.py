"""A crawl that cannot reach the state must stop in minutes, not spend its budget.

2026-12-21, run 50891362924: every request from that run's machine timed out
(the site answered a browser in 0.2s at the same time). The crawl spent 100
minutes on 70 providers, saved nothing and held the capture queue for two hours.
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import fetch_ocfs as fo  # noqa: E402


def _world(tmp_path, monkeypatch, n=40):
    reg = {str(i): {"facility_id": str(1000 + i), "program_type": "GFDC"} for i in range(n)}
    (tmp_path / "reg.json").write_text(json.dumps(reg), encoding="utf-8")
    (tmp_path / "cache.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(fo, "OUT", str(tmp_path / "reg.json"))
    monkeypatch.setattr(fo, "PROFILE_CACHE", str(tmp_path / "cache.json"))
    calls = []
    return calls


def test_nothing_reachable_stops_after_the_first_few_providers(tmp_path, monkeypatch, capsys):
    calls = _world(tmp_path, monkeypatch)

    def dead(url, *a, **k):
        calls.append(url)
        raise OSError("timed out")
    monkeypatch.setattr(fo, "_get_page", dead)
    with pytest.raises(SystemExit) as e:
        fo.scrape_profiles(delay=0, time_budget_min=100)
    assert e.value.code == 3
    assert len(calls) <= fo.FAIL_FAST + 2            # not 40, and not 100 minutes' worth
    out = capsys.readouterr().out
    assert "OCFS crawl cannot reach the state" in out and "timed out" in out


def test_one_success_means_the_site_is_reachable_and_the_crawl_carries_on(tmp_path, monkeypatch):
    calls = _world(tmp_path, monkeypatch, n=30)
    ok_fid = "1000"

    def flaky(url, *a, **k):
        calls.append(url)
        if ok_fid in url:
            if "GetProgramInfo" in url:
                return "<td>Program Status:</td><td>Open</td><td>.</td>"
            if "GetInspectionHistory" in url:
                return "<div>This program has no inspection history to view</div>"
            return "<div>nothing</div>"
        raise OSError("timed out")
    monkeypatch.setattr(fo, "_get_page", flaky)
    with pytest.raises(SystemExit):                 # the end-of-run gate still fails a bad run
        fo.scrape_profiles(delay=0)
    tried = {u.rstrip("/").rsplit("/", 1)[-1] for u in calls if "GetProgramInfo" in u}
    assert len(tried) == 30                         # it did not give up early
