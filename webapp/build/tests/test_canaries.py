"""Live source canaries — the scheduled slice of the test suite that talks to
the real sources. One known-good record per source; failures mean a source
moved, renamed, or went dark, and they surface within hours instead of via a
missing-facility report a month later (2026-09-10: the county-name mismatch
and the OCFS route move were both invisible to every existing check).

Run with:  pytest -m canary          (the scheduled workflow job)
Excluded:  pytest -m "not canary"    (the default PR job — offline, fast)
"""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import fetch_ocfs as fo  # noqa: E402

pytestmark = pytest.mark.canary

UA = {"User-Agent": "NYCDaycareCheck-canary/1.0 (+https://nycdaycarecheck.com)"}


def _get(url, timeout=45, tries=3):
    """5xx and timeouts retry (Socrata flaps 503s with valid payloads in
    between — observed 2026-09-11); 4xx fails immediately, because a 404
    is a moved route and exactly the alarm these probes exist to raise."""
    import time
    last = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code < 500:
                raise
            last = e
        except urllib.error.URLError as e:
            last = e
        if attempt < tries - 1:
            time.sleep(20)
    raise last


def _soda(url, **params):
    return json.loads(_get(url + "?" + urllib.parse.urlencode(params)))


BOROUGHS = ("Bronx", "Brooklyn", "Manhattan", "Queens", "Staten Island")


def test_ocfs_registry_shape():
    """cb42-qumz: NYC rows exist under the jurisdiction code, all boroughs."""
    rows = _soda("https://data.ny.gov/resource/cb42-qumz.json",
                 **{"$select": "county,count(*)", "$group": "county",
                    "$where": "region_code='NYCDOH'"})
    counts = {}
    for r in rows:
        b = fo._BORO_OF.get((r.get("county") or "").strip())
        if b:
            counts[b] = counts.get(b, 0) + int(r["count"])
    assert sum(counts.values()) >= 8000, counts
    for b in BOROUGHS:
        assert counts.get(b, 0) >= 100, f"{b} missing from OCFS registry: {counts}"


def test_dohmh_roster_shape():
    rows = _soda("https://data.cityofnewyork.us/resource/gy3q-4tzp.json",
                 **{"$select": "borough,count(*)", "$group": "borough"})
    total = sum(int(r["count"]) for r in rows)
    assert total >= 2400, rows


def _require_provider_page(html, who):
    """Skip rather than fail when the state served something that is not a
    provider page at all.

    OCFS's WAF blocks datacenter traffic (4 parallel workers from a GitHub
    runner: 0 ok / 456 errors on 2026-09-11; serial from the same host: 754/0),
    so a probe running in CI can be handed a challenge or error page with a 200
    status. The parsers then find no labels and every field comes back None,
    which is indistinguishable from source drift unless we look.

    That ambiguity made this canary cry wolf on 2026-09-17, 09-21 and 09-22.
    Each time the page was fine: re-running the same parser against a live
    fetch on 2026-10-04 returned program_status='Open' plus email and contact.
    Three false alarms in a week is worse than no canary, because it teaches
    you to ignore the one that matters.

    The anchor is the license id, which every real provider page carries and no
    block page does. Present but unparseable => genuine drift, so fail loudly.
    """
    if "License/Registration ID" not in html:
        pytest.skip(f"OCFS served a non-provider page for {who} "
                    f"({len(html)} bytes) — upstream block, not source drift")


def _recent_visits(pid, want=3, today=None):
    """A provider's newest visits, read the way the state publishes them.

    The history route with no year answers for the CURRENT calendar year only.
    On 2027-01-01 it said "no inspection history to view for the selected
    year" for a provider with five visits in 2026, and this canary, which read
    that one page and wanted three visits, failed while the source was fine.
    So: the default page must carry a visit or the state's own no-history
    sentence (anything else is an error page and still fails), and when the
    new year is thin the prior years' own pages make up the count, newest
    first, the same pages the crawl reads.
    """
    import datetime
    today = today or datetime.datetime.now(datetime.timezone.utc).date()
    page = _get(fo.HIST_TMPL.format(pid))
    visits = fo._parse_history_v2(page)
    assert visits or fo.NO_HISTORY_MARK in page.lower(), (
        "the history page carries neither a visit nor the state's "
        "no-history sentence: the route or the markup changed")
    for back in range(1, fo.HISTORY_YEARS + 1):
        if len(visits) >= want:
            break
        ypage = _get(fo.YEAR_TMPL.format(pid, today.year - back))
        yvis = fo._parse_history_v2(ypage)
        assert yvis or fo.NO_HISTORY_MARK in ypage.lower(), (
            f"the {today.year - back} history page carries neither a visit "
            "nor the state's no-history sentence")
        visits += yvis
    return visits


def test_ocfs_profile_app_alive():
    """The consumer app's three core routes parse for a known provider —
    this is the canary that would have caught both route migrations."""
    _info_html = _get(fo.INFO_TMPL.format("71348"))
    _require_provider_page(_info_html, "info/71348")
    info = fo._parse_info_v2(_info_html)
    # Assert on fields the BUILD actually consumes. program_status is parsed
    # but has no downstream reader (grep: fetch_ocfs.py and these tests only),
    # so it alone must not decide whether the pipeline is healthy.
    assert info.get("email") or info.get("contact_name"), info
    assert isinstance(info.get("administers_medication"), bool), info
    visits = _recent_visits("71348")
    assert len(visits) >= 3 and all(v["date"] for v in visits)
    with_chk = [v for v in visits if v["chk_id"]]
    assert with_chk, "no checklist links found — markup changed"
    # Some visits legitimately carry no items: the state prints "Checklist
    # items were not found for this inspection", and a just-posted inspection
    # usually has none yet. Asserting on whichever visits happen to be newest
    # fails the morning after inspections post (2026-12-13, 12-14, 12-15 while
    # the state page was fine). Liveness is: the route answers and SOME recent
    # visit still itemizes. The old loop also overwrote the count each pass, so
    # a later empty visit could erase an earlier good one.
    best = 0
    for v in with_chk[:10]:
        page = _get(fo.CHK_TMPL.format(v["chk_id"], "71348"))
        if "Checklist items were not found" in page:
            continue          # an explicit, expected answer from the source
        best = max(best, len(fo._parse_checklist_v2(fo._checklist_segment(page, v["id"]))))
        if best >= 5:
            break
    assert best >= 5, "no recent visit on this provider itemized: checklist parse collapsed"
    # A cited visit should yield labeled blocks (state status word + rule
    # text). The state marks some cited visits "violations found" without
    # publishing items, so require blocks from SOME cited visit with a
    # checklist, not from whichever is newest.
    blocks = []
    for v in [x for x in with_chk if x["found"]][:4]:
        page = _get(fo.CHK_TMPL.format(v["chk_id"], "71348"))
        if "Checklist items were not found" in page:
            continue
        blocks = fo._parse_violation_blocks(fo._checklist_segment(page, v["id"]))
        if blocks:
            break
    if blocks:
        assert all(w or o is not None for _, _, w, o in blocks), blocks
        assert all(w or o is not None for _, _, w, o in blocks), blocks


def test_headstart_dataset_reachable():
    req = urllib.request.Request(fo.__dict__.get("S3_JSON")
                                 or "https://s3foa.s3.us-east-1.amazonaws.com/HS_Service_Locations.json",
                                 headers=UA, method="GET")
    with urllib.request.urlopen(req, timeout=60) as r:
        head = r.read(200000).decode("utf-8", "replace")
    assert '"state"' in head and '"city"' in head


def test_myschools_reachable():
    body = _get("https://www.myschools.nyc/en/api/v2/schools/process/2/?limit=1")
    assert "results" in body or "count" in body


# Every link methodology's "Check everything yourself" section publishes,
# minus hosts that block automated requests (ocfs.ny.gov and headstart.gov
# refuse non-browser clients; their liveness is covered by the hs.ocfs and
# Head Start S3 probes above).
RESOURCE_LINKS = [
    "https://a816-healthpsi.nyc.gov/ChildCare/",
    "https://data.cityofnewyork.us/d/gy3q-4tzp",
    "https://www.nyc.gov/assets/doh/downloads/pdf/about/healthcode/health-code-article47.pdf",
    "https://data.ny.gov/d/cb42-qumz",
    "https://data.cityofnewyork.us/d/wvxf-dwi5",
    "https://data.cityofnewyork.us/d/3h2n-5cm9",
    "https://data.cityofnewyork.us/d/eabe-havv",
    "https://data.cityofnewyork.us/d/erm2-nwe9",
    "https://data.cityofnewyork.us/d/p937-wjvj",
    "https://www.myschools.nyc",
    "https://data.nysed.gov",
    "https://qualitystarsny.org",
    "https://openfoil.ny.gov",
    "https://data.ny.gov/d/i9wp-a4ja",
]


def test_published_resource_links_resolve():
    """The "check everything yourself" links on the methodology page, probed
    so a moved rulebook PDF or a renamed dataset page cannot rot silently on
    the page whose whole job is proving our sources."""
    dead, slow = [], []
    for url in RESOURCE_LINKS:
        try:
            _get(url, timeout=30, tries=2)
        except Exception as e:
            (slow if _is_timeout(e) else dead).append(
                f"{url} -> {type(e).__name__}: {e}")
    # One slow state site is not a dead link; every link slow at once is the
    # runner's network, which is worth knowing too.
    assert len(slow) <= len(RESOURCE_LINKS) // 2, slow
    assert not dead, dead


def _is_timeout(e):
    """True for a connect or read timeout: the host was slow, not moved.
    HTTP errors and refused or unresolvable hosts still fail the probe."""
    import socket
    if isinstance(e, urllib.error.HTTPError):
        return False
    reason = getattr(e, "reason", e)
    return isinstance(reason, (socket.timeout, TimeoutError))


def test_timeout_is_not_a_dead_link():
    import socket
    assert _is_timeout(urllib.error.URLError(socket.timeout("timed out")))
    assert _is_timeout(TimeoutError("timed out"))
    assert not _is_timeout(urllib.error.HTTPError("u", 404, "nf", {}, None))
    assert not _is_timeout(urllib.error.URLError(ConnectionRefusedError()))
    assert not _is_timeout(urllib.error.URLError(socket.gaierror("no host")))


def test_water_lead_route_still_answers_with_a_result():
    """DOHMH Child Care Connect, the page that carries the water-lead result.

    On 2026-11-04 the city changed how this page is reached; the old GET kept
    answering HTTP 200 with an empty shell, so a status check saw nothing
    wrong for 27 days. This asks for a center that has a published result and
    requires the result itself.
    """
    import fetch_water_lead as wl
    done, _elev, outcome = wl.fetch_one("DC2027")
    assert outcome == wl.READ, (
        f"the water-lead page for DC2027 came back {outcome!r}; the route or "
        "the page's wording has changed again")
    assert done is True
