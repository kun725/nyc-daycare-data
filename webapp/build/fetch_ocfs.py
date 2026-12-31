#!/usr/bin/env python3
"""
NYC Daycare Check — OCFS home-based registry fetcher (Phase F1).

Pulls the NYS OCFS "Child Care Regulated Programs" dataset (data.ny.gov,
`cb42-qumz`) via the Socrata SODA API for the five NYC counties. This dataset
is FREE, has no key requirement (an app token only raises rate limits), and is
updated daily.

Why this exists: our home-based (OCFS) tier already carries registry basics
(name, capacity, coords, status), but it lacks the per-facility OCFS PROFILE
URL — `hs.ocfs.ny.gov/dcfs/Profile/Index/{facility_id}` — which is the only
place individual inspection/violation history is published. This script
captures that facility_id + profile URL per provider and writes a sidecar map:

    webapp/data/processed/ocfs_profiles.json   { "<license/key>": {facility_id, profile_url, ...} }

build_data.py / the Phase-F2 profile scraper consume that map. We do NOT fake
inspection data here — F1 only enriches the registry and unlocks F2.

Usage:
    python webapp/build/fetch_ocfs.py            # fetch NYC registry -> sidecar
    python webapp/build/fetch_ocfs.py --offline  # report from existing sidecar only

Legality/etiquette: official open-data API, public data; we identify a UA and
page politely. (Profile scraping itself lives in F2, rate-limited.)
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import datetime as _dt
import re as _re
import html as _html
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.normpath(os.path.join(HERE, "..", "data", "processed", "ocfs_profiles.json"))

SODA = "https://data.ny.gov/resource/cb42-qumz.json"
# BOTH county-name schemes, because this dataset uses BOROUGH names
# (Brooklyn / Manhattan / Staten Island) where most NY datasets use legal
# county names (Kings / New York / Richmond). The original list used legal
# names only; Bronx and Queens are spelled the same in both schemes, so the
# query silently returned two boroughs for the site's entire life and every
# downstream count looked plausible (found 2026-09-10 via a launch-thread
# missing-facility report). Querying all eight names is harmless (a name
# matches in whichever scheme the state uses) and survives a future rename.
NYC_COUNTIES = ["Bronx", "Brooklyn", "Kings", "Manhattan", "New York",
                "Queens", "Richmond", "Staten Island"]
# Normalized borough for the coverage check below.
_BORO_OF = {"Bronx": "Bronx", "Brooklyn": "Brooklyn", "Kings": "Brooklyn",
            "Manhattan": "Manhattan", "New York": "Manhattan",
            "Queens": "Queens", "Richmond": "Staten Island",
            "Staten Island": "Staten Island"}
# 2026-07: OCFS's redesign moved profiles from /dcfs/Profile/Index/{id} (now
# 404) to /DCFS1/Profile/Index/{id}. The new route is a plain un-gated GET —
# the reCAPTCHA on the redesigned app covers only its search-form POSTs, which
# this pipeline never touches (facility ids come from the cb42-qumz roster).
PROFILE_TMPL = "https://hs.ocfs.ny.gov/dcfs/Search/GetProgramInfo/{}"
# The profile page's "24-month" history quietly OMITS rows (verified: facility
# 621637 was missing a violations-found Sep 2024 visit and a Mar 2025 visit
# that the search surface's per-year endpoint returns). So the per-year
# endpoint is the authoritative filler: fetch each of the last 4 calendar
# years and merge, keeping the profile's rows where they overlap (only those
# carry itemized violation detail). Final history is capped at 36 months so
# the site's "last 3 years" framing is backed by exactly that window.
YEAR_TMPL = "https://hs.ocfs.ny.gov/dcfs/Search/GetInspectionHistory?id={}&year={}"
UA = "NYCDaycareCheck/1.0 (+https://nycdaycarecheck.com; public-data ingest)"
APP_TOKEN = os.environ.get("SOCRATA_APP_TOKEN")  # optional, raises rate limit
WORKERS = int(os.environ.get("OCFS_WORKERS", "8"))  # concurrent profile fetches


def soda_get(where, limit=1000, offset=0):
    params = {"$where": where, "$limit": limit, "$offset": offset,
              "$order": "facility_id"}
    url = SODA + "?" + urllib.parse.urlencode(params)
    headers = {"User-Agent": UA}
    if APP_TOKEN:
        headers["X-App-Token"] = APP_TOKEN
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def key_for(row):
    """Stable join key to match against our processed OCFS records."""
    lic = (row.get("facility_id") or "").strip()
    return lic or (row.get("facility_name", "") + "|" + row.get("zip_code", "")).lower()


def fetch_all():
    # Primary filter is the JURISDICTION marker, not county names: NYC rows
    # carry region_code NYCDOH (verified equal to the 8-name county union,
    # 8,575 = 8,575, 2026-09-10). County names stay only as the fallback arm
    # so a change to either field alone cannot starve the pull again.
    where = "region_code='NYCDOH' OR county in({})".format(
        ",".join("'%s'" % c for c in NYC_COUNTIES))
    out, offset = {}, 0
    while True:
        # A page failure USED to break the loop and write whatever had been
        # collected: one Socrata flake produced a 4,000-row "registry" out of
        # 8,569 (seen 2026-09-12). Retry, then refuse to write a partial pull
        # — a truncated registry silently un-publishes real providers.
        rows = None
        # Patient backoff: a Socrata 503 is usually a short outage, not a
        # dead source, and the whole run aborts rather than write a partial
        # registry. Four tries inside one minute (the original spacing) gave
        # up while the host was merely busy and cost a capture cycle
        # (2026-09-19); 30s/1m/2m/4m/8m rides out the common blips.
        for attempt in range(5):
            try:
                rows = soda_get(where, 1000, offset)
                break
            except Exception as e:
                print(f"  ! fetch failed at offset {offset} (attempt {attempt + 1}): {e}")
                if attempt < 4:
                    time.sleep(30 * (2 ** attempt))
        if rows is None:
            print(f"::error title=OCFS registry pull truncated::Failed at offset "
                  f"{offset} after 4 attempts; refusing to write a partial registry.")
            sys.exit(4)
        if not rows:
            break
        for row in rows:
            fid = (row.get("facility_id") or "").strip()
            if not fid:
                continue
            out[key_for(row)] = {
                "facility_id": fid,
                "profile_url": PROFILE_TMPL.format(fid),
                "program_type": row.get("program_type"),
                "status": row.get("facility_status"),
                "county": row.get("county"),
                "name": row.get("facility_name"),
                "zip": row.get("zip_code"),
                # Kept since 2026-09-11 so the registry can MINT raw facility
                # records for providers licensed after the original seed (the
                # seed was frozen; see mint_missing_homebased below).
                "address": " ".join(x for x in (
                    (row.get("street_number") or "").strip(),
                    (row.get("street_name") or "").strip()) if x) or None,
                "latitude": row.get("latitude"),
                "longitude": row.get("longitude"),
                "phone": (row.get("phone_number") or "").strip() or None,
                "total_capacity": row.get("total_capacity"),
                # Parent-relevant registry depth (surfaced on home-based pages):
                # how long the provider has operated, license validity window,
                # and the per-age capacity mix behind the single total.
                "opened_date": (row.get("facility_opened_date") or "")[:10] or None,
                "license_issue_date": (row.get("license_issue_date") or "")[:10] or None,
                "license_expiration_date": (row.get("license_expiration_date") or "")[:10] or None,
                "capacity_mix": {k: int(v) for k, v in {
                    "infant": row.get("infant_capacity"),
                    "toddler": row.get("toddler_capacity"),
                    "preschool": row.get("preschool_capacity"),
                    "school_age": row.get("school_age_capacity"),
                }.items() if v and str(v).isdigit() and int(v) > 0} or None,
            }
        offset += len(rows)
        print(f"  …{offset} NYC programs")
        time.sleep(1.0)  # polite
        if len(rows) < 1000:
            break
    # Coverage gate: every borough must be represented, loudly. This exact
    # failure (a county-name mismatch starving three boroughs) ran silent
    # from the initial commit because nothing ever compared what we RECEIVED
    # against the city's real shape. Absence has no row to audit, so the
    # check has to live here, at the point of receipt.
    by_boro = {}
    for rec in out.values():
        b = _BORO_OF.get((rec.get("county") or "").strip(), "?")
        by_boro[b] = by_boro.get(b, 0) + 1
    print("  registry by borough:", by_boro)
    missing = [b for b in ("Bronx", "Brooklyn", "Manhattan", "Queens", "Staten Island")
               if by_boro.get(b, 0) < 25]
    if missing:
        print(f"::warning title=OCFS registry borough gap::No/low home-based rows for: {', '.join(missing)} — "
              "the upstream county naming may have changed again. Investigate before trusting home-based coverage.")
    return out


PROFILE_CACHE = os.path.normpath(os.path.join(HERE, "..", "data", "processed", "ocfs_violations.json"))


# ── Crawler v2 (2026-09-10): OCFS moved apps AGAIN — /DCFS1/ now 404s for
# every provider (histories silently frozen since ~Aug 12 until the L4 age
# gate existed to notice). The live app is server-rendered under
# /dcfs/Search/: GetProgramInfo/{id} (status + QUALITYstars + medication
# flags), GetInspectionHistory/{id} (every visit: date, type, violations
# found, inspection id, checklist link), InspectionCheckList?inspectionId=
# (per-visit item-level detail: reg code, requirement text, compliance
# Y/N/N-O/N-A/P-V, corrected on-site), GetComplaintHistory/{id}.
# The new app does NOT publish per-violation corrected status or an
# uncorrected-total, so v2 DERIVES openness and says so: a violation is
# open when its code's latest appearance is Noncompliant without on-site
# correction, or Prior-Violation in the latest visit. Cached pre-Aug-12
# entries keep their state-published statuses; only new visits append.
def _now():
    return _dt.datetime.now(_dt.timezone.utc).isoformat()

INFO_TMPL = "https://hs.ocfs.ny.gov/dcfs/Search/GetProgramInfo/{}"
HIST_TMPL = "https://hs.ocfs.ny.gov/dcfs/Search/GetInspectionHistory/{}"
CHK_TMPL = "https://hs.ocfs.ny.gov/dcfs/search/InspectionCheckList?inspectionId={}&facilityId={}"
CMP_TMPL = "https://hs.ocfs.ny.gov/dcfs/Search/GetComplaintHistory/{}"

def _get_page(url, timeout=25, attempts=3):
    last = None
    for a in range(attempts):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError:
            raise                       # 404/403 are real answers, not flakes
        except Exception as e:
            last = e
            time.sleep(2 * (a + 1))
    raise last

def _piped(html_text):
    t = _re.sub(r"<script.*?</script>", " ", html_text, flags=_re.S)
    t = _re.sub(r"<[^>]+>", "|", t)
    t = _html.unescape(t)
    return _re.sub(r"[\s|]*\|[\s|]*", "|", t)

def _parse_info_v2(page):
    p = _piped(page)
    def flag(label):
        m = _re.search(_re.escape(label) + r"\|?:?\|(Yes|No)", p, _re.I)
        return (m.group(1).lower() == "yes") if m else None
    out = {"qs_participant": flag("QUALITYstarsNY Participant"),
           "administers_medication": flag("Administers Medication"),
           "removed_from_referral": flag("Removed from Referral List")}
    m = _re.search(r"Program Status:\|([A-Za-z ]{2,30})\|", p)
    if m: out["program_status"] = m.group(1).strip()
    # The state-published contact email for the licensed business (the same
    # basis as the DOE-listed Pre-K emails). Absent when the provider lists
    # none.
    m = _re.search(r"Email:\|([^|]+@[^|]+?)\|", p)
    if m: out["email"] = m.group(1).strip()
    m = _re.search(r"Contact Name:\|([^|]{3,80}?)\|", p)
    if m: out["contact_name"] = _re.sub(r"\s{2,}", " ", m.group(1).strip())
    return out

# ── Per-year history (2026-11-20) ───────────────────────────────────────────
# GetInspectionHistory/{id} with no year returns the CURRENT calendar year
# only. Verified on provider 441669: the default page listed 5 visits, all
# 2026, while ?id=441669&year=2025 listed 5 more and &year=2024 another 6
# (six of those eleven with violations found). The crawler read only the
# default page, so every provider first crawled after the state's September
# 2026 app move held no visit before 2026: 2,885 of 7,626 providers with any
# visit. It would also have dropped late-2026 visits on January 1.
# YEAR_TMPL was defined for exactly this and never called.
HISTORY_YEARS = 3          # prior calendar years held besides the current one
YEAR_SETTLE = "-02-15"     # a year is final once read on or after Feb 15 of the next
# 2026-11-29: an empty year page is not proof of an empty year. Provider 860493
# (licensed 2020) was read on 2026-11-23 and stamped with no visit before 2026;
# six days later the state's 2025 page listed five visits and its 2024 page
# three. Four neighbours in the same crawl hour had the same hole. So a year
# that came back with no visit stays due until a crawl on a LATER day finds it
# empty again, and a page that carries neither a visit nor the state's own
# "no inspection history" sentence is a failed read, not an empty year.
EMPTY_CONFIRM = 2
NO_HISTORY_MARK = "no inspection history"
# The cause, seen live 2026-11-29 on provider 72070: the state's app answers
# some requests with a redirect to its own /Home/Error page ("An error occurred
# while processing your request"), HTTP 200. That page has no visits on it, so
# it read as an empty year. For 72070 every page errors, every time; such a
# provider is retried on this spacing, not on every run.
SUSPECT_RETRY_DAYS = 3
FAIL_FAST = 8       # providers failed in a row from the start before the crawl gives up


def _today():
    return _dt.datetime.now(_dt.timezone.utc).date()


def _years_due(entry, today):
    """Prior calendar years whose own page still has to be read, newest first.
    A past year is read once and then left alone; the year that just ended is
    re-read until Feb 15 so visits the state posts late are not lost."""
    read = entry.get("hist_years") or {}
    due = []
    for y in range(today.year - 1, today.year - HISTORY_YEARS - 1, -1):
        if ((read.get(str(y)) or "") < f"{y + 1}{YEAR_SETTLE}" or _year_unconfirmed(entry, y)
                or _year_holds_open(entry, y) or _year_holds_bare(entry, y)
                or _year_holds_unitemized(entry, y) or _flag_open(entry)):
            due.append(y)
    return due


def _holds_year(entry, y):
    return any((i.get("date") or "").startswith(str(y))
               for i in entry.get("inspections") or [])


def _empty_reads(entry, y):
    """Crawls, on separate days, that found year y's page empty. Entries
    written before the count existed carry a stamp only: that read counts once."""
    he = entry.get("hist_empty") or {}
    if str(y) in he:
        return int(he[str(y)])
    return 1 if str(y) in (entry.get("hist_years") or {}) else 0


def _year_unconfirmed(entry, y):
    """We hold no visit for year y and have not yet seen its page empty twice."""
    return not _holds_year(entry, y) and _empty_reads(entry, y) < EMPTY_CONFIRM


def _suspect_empty(entry, rec, today):
    """A provider open before a recent year that holds no visit in it, on one
    read only. These are re-read at the next crawl instead of waiting out the
    refresh window: an inspected program with a blank year is the shape of the
    2026-11-23 hole."""
    if not entry or not entry.get("fetched_at"):
        return False
    if entry["fetched_at"][:10] > (today - _dt.timedelta(days=SUSPECT_RETRY_DAYS)).isoformat():
        return False
    if entry.get("history_unreadable"):
        return True                 # the state's page errored last time: ask again
    opened = str((rec or {}).get("opened_date") or (rec or {}).get("license_issue_date") or "")[:4]
    if not opened.isdigit():
        return False
    return any(int(opened) < y and _year_unconfirmed(entry, y)
               for y in (today.year - 1, today.year - 2))


# 2026-12-21: a visit already held was never opened again, so the status word
# the state printed on the day we first read it stayed on our page for good.
# Provider 661425, visit 2026-08-06: we showed 416.14(c) as "Not Corrected";
# the state's checklist for that same visit says "Corrected". 6,455 items on
# 2,186 visits at 1,703 providers were held as "Not Corrected" that day, and a
# sample of 31 of them read 19 Corrected, 5 Program Closed, 7 Not Corrected at
# the state. So a held visit with an uncorrected item is read again whenever
# its provider is crawled, and a provider holding one that was never read
# again is crawled now instead of waiting out the refresh window.
OPEN_WORDS = ("Not Corrected", "Prior Violation - observed again")


def _open_items(insp):
    return [v for v in (insp.get("violations") or []) if v.get("status") in OPEN_WORDS]


def _unchecked_open(entry):
    """Held visits with an uncorrected item whose status was never read again."""
    return [i for i in ((entry or {}).get("inspections") or [])
            if _open_items(i) and not i.get("status_checked")]


def _year_holds_open(entry, y):
    return any((i.get("date") or "").startswith(str(y)) and _open_items(i)
               for i in (entry.get("inspections") or []))


def _apply_status_reread(insp, blocks, today):
    """Replace a held visit's items with the state's current labeled blocks.
    A read that yields no block changes nothing: what we hold is kept, never
    blanked. Returns how many items stopped being uncorrected (None = no read)."""
    if not blocks:
        return None
    before = len(_open_items(insp))
    insp["violations"] = [
        {"code": code, "desc": desc,
         "status": ("Corrected on-Site" if onsite else (word or "Not Corrected"))}
        for code, desc, word, onsite in blocks]
    insp["status_checked"] = today.isoformat()
    insp.pop("not_itemized", None)
    return max(0, before - len(_open_items(insp)))


# 2026-12-21, second half of the same fault. The crawler before this one stored
# a cited visit as a bare row: "Violations Found" and nothing else. This one
# skips every visit it already holds, so those rows never got the item list the
# state publishes for them: 6,759 cited visits on 2,845 listed providers. And
# the old app's one-word provider flag ("uncorrected: Yes") was kept as the
# count wherever no held item was open, so a page said "open violations: 1"
# with nothing to show for it. Read at the state that day: provider 71348,
# every item Corrected (flag stale); 733353, twelve items Not Corrected on two
# June visits we held bare (flag understated); 316682, two Not Corrected on a
# 2024 visit held bare.
#
# So: a held cited visit with no item list is fetched like a new one whenever a
# page that lists it is read; a year holding one stays due; a provider still on
# the old flag has every year in the window read once, now; and when all of
# those pages were read with nothing left pending, the count comes from the
# items and the flag is gone.


def _lacks_detail(insp):
    """Cited, and we hold neither the items nor the state's 'not itemized'."""
    return bool(insp.get("had_violation") and not insp.get("violations")
                and not insp.get("not_itemized"))


def _needs_detail(insp):
    """_lacks_detail on a row the earlier crawler left (not one this crawler
    is already retrying after a failed fetch)."""
    return _lacks_detail(insp) and not insp.get("details_pending")


def _bare_cited(insp):
    """_needs_detail, and not yet known to be missing from the state's page."""
    return _needs_detail(insp) and not insp.get("not_listed")


def _year_holds_bare(entry, y):
    """A visit in year y still waits for its item list. Includes one whose
    fetch failed: its year was stamped read long ago, so without this the row
    was never seen again and stayed blank."""
    return any((i.get("date") or "").startswith(str(y)) and i.get("id")
               and _lacks_detail(i) and not i.get("not_listed")
               for i in (entry.get("inspections") or []))


# 2026-12-24: "not itemized" was final. A row marked so was never opened
# again, whatever the reason the first read came back empty (see NO_GRID_MARK;
# for the rest the cause is not established). 462 such rows on 369 listed
# providers that day. Now a row marked so is read again: once as soon as its
# page is next read, then every ITEMIZE_RECHECK_DAYS while its page is read.
ITEMIZE_RECHECK_DAYS = 30


def _unitemized(insp):
    return bool(insp.get("had_violation") and insp.get("not_itemized"))


def _itemize_due(insp, today):
    return _unitemized(insp) and (insp.get("itemize_checked") or "") < (
        today - _dt.timedelta(days=ITEMIZE_RECHECK_DAYS)).isoformat()


def _itemize_unchecked(entry):
    """Rows marked "not itemized" by a crawler that never asked twice."""
    return [i for i in ((entry or {}).get("inspections") or [])
            if _unitemized(i) and not i.get("itemize_checked")]


def _year_holds_unitemized(entry, y):
    return any((i.get("date") or "").startswith(str(y))
               for i in _itemize_unchecked(entry))


# 2026-12-24: the state's new app lists a complaint inspection on the
# provider's Complaint History page, not on the Inspection History page. This
# crawler read only the count from that page, so (a) no complaint inspection
# after the old app went away (the newest we held was dated 2026-08-03) was
# captured, and (b) the 132 we held from the old app were never read again:
# 20 of them still showed an item as uncorrected. Read at the state that day,
# 3 of 3: every item Corrected (736330, 213247, 902225), and the status word
# on two had moved from "Investigation Pending" to "Substantiated".
CMP_YEAR_TMPL = "https://hs.ocfs.ny.gov/dcfs/Search/GetComplaintHistory?id={}&year={}"
NO_COMPLAINT_MARK = "no complaint history"


def _is_complaint(insp):
    return bool(insp.get("complaint") or "omplaint" in (insp.get("type") or ""))


def _parse_complaint_visits(page):
    """Complaint inspections from GetComplaintHistory:
    [{date, type, found, chk_id}]. Same shape as the history page: each
    visit's checklist link opens its block. type is the state's status word,
    e.g. "Complaint (Substantiated)"."""
    links = [(m.start(), m.group(1))
             for m in _re.finditer(r'inspectionId=(\d+)', page)]
    out = []
    for k, (pos, chk_id) in enumerate(links):
        end = links[k + 1][0] if k + 1 < len(links) else len(page)
        p = _piped(page[pos:end])
        d = _re.search(r"Complaint Date:\|?\s*(\d{2}/\d{2}/\d{4})", p)
        if not d:
            continue
        f = _re.search(r"Violations found:\|?\s*(Yes|No)", p, _re.I)
        s = _re.search(r"Complaint Status:\|?\s*([^|]{3,60})", p)
        mm, dd, yy = d.group(1).split("/")
        out.append({"date": f"{yy}-{mm}-{dd}",
                    "type": (s.group(1).strip() if s else "Complaint"),
                    "found": bool(f and f.group(1).lower() == "yes"),
                    "chk_id": chk_id})
    return out


def _complaint_dates(page):
    """Every complaint date the page prints, with or without a checklist link."""
    return {f"{y}-{m}-{d}" for m, d, y in
            _re.findall(r"Complaint Date:\|?\s*(\d{2})/(\d{2})/(\d{4})", _piped(page))}


def _merge_complaint_visits(entry, rows, today, get_chk, chk_allow):
    """Bring the complaint inspections the state lists into entry["inspections"].
    A row we hold is matched by its checklist id, else by being the one
    complaint visit we hold on that date, else by the Inspection ID its
    checklist page prints. A held row gets the state's current status word,
    and its items are read again while any is uncorrected or missing. A row we
    do not hold is added as a new visit.
    -> {"seen": ids and checklist ids matched, "new": n, "reread": n,
        "cleared": n, "itemized": n}"""
    insps = entry.setdefault("inspections", [])
    out = {"seen": set(), "new": 0, "reread": 0, "cleared": 0, "itemized": 0}
    for row in rows:
        chk_id, date = row["chk_id"], row["date"]
        held = next((i for i in insps if i.get("chk_id") == chk_id), None)
        if held is None:
            same_day = [i for i in insps if i.get("date") == date
                        and _is_complaint(i) and not i.get("chk_id")]
            if len(same_day) == 1:
                held = same_day[0]
        wants_page = row["found"] and (
            held is None or _open_items(held) or _lacks_detail(held)
            or held.get("details_pending") or _itemize_due(held, today))
        page = None
        if wants_page and chk_allow():
            try:
                page = get_chk(chk_id)
            except Exception:
                page = None
        iid = _page_inspection_id(page) if page else ""
        if held is None and iid:
            held = next((i for i in insps if i.get("id") == iid), None)
        blocks = []
        if page is not None:
            blocks = _parse_violation_blocks(
                _checklist_segment(page, (held or {}).get("id") or iid, date))
        if held is None:
            insp = {"date": date, "type": row["type"], "id": iid,
                    "result": "Violations Found" if row["found"] else "No Violations Found",
                    "had_violation": row["found"], "violations": [],
                    "chk_id": chk_id, "complaint": True}
            if row["found"]:
                if page is None:
                    insp["details_pending"] = True
                elif blocks:
                    _apply_status_reread(insp, blocks, today)
                else:
                    insp["not_itemized"] = True
                    insp["itemize_checked"] = today.isoformat()
            insps.append(insp)
            out["new"] += 1
        else:
            held["chk_id"] = chk_id
            held["complaint"] = True
            if row["type"] and held.get("type") != row["type"]:
                held["type"] = row["type"]          # Pending -> Substantiated
            if page is not None:
                was_open = bool(_open_items(held))
                was_blank = not held.get("violations")
                cleared = _apply_status_reread(held, blocks, today)
                held.pop("details_pending", None)
                held.pop("not_listed", None)
                if cleared is None:
                    if was_blank:
                        held["not_itemized"] = True
                    if held.get("not_itemized"):
                        held["itemize_checked"] = today.isoformat()
                elif was_open:
                    out["reread"] += 1
                    out["cleared"] += cleared
                elif was_blank:
                    out["itemized"] += 1
            insp = held
        out["seen"].add(chk_id)
        if insp.get("id"):
            out["seen"].add(insp["id"])
    return out


# 2026-12-24: provider 259483. We held a Monitoring visit of 2026-11-24
# (2026-I-NYCDOH-119568) with six items Not Corrected. The state now lists a
# different visit on that date (…-124482), no violations, and the first is on
# neither of its pages. A visit the state has taken down was kept here for
# good, items and all. Now: a visit of the current year that a good read of
# both pages does not list is noted; when a second read on a later day agrees
# it is moved out of "inspections" into "withdrawn" (kept, never published).
# Seen again in between, the note is dropped.
GONE_CONFIRM = 2


def _gone_pending(entry, today):
    """Holds a visit seen missing once, and not yet looked for again today."""
    return any((i.get("gone") or {}).get("last", "9") < today.isoformat()
               for i in ((entry or {}).get("inspections") or []))


def _note_gone(entry, this_year, seen, complaint_dates, today):
    """Mark or withdraw current-year visits the state lists nowhere.
    -> (noted_once, withdrawn_now)"""
    keep, noted, out = [], 0, []
    for i in entry.get("inspections") or []:
        listed = (not i.get("id") or not (i.get("date") or "").startswith(this_year)
                  or i["id"] in seen or (i.get("chk_id") and i["chk_id"] in seen)
                  or (_is_complaint(i) and i.get("date") in complaint_dates))
        if listed:
            i.pop("gone", None)
            keep.append(i)
            continue
        g = dict(i.get("gone") or {})
        if g.get("last") != today.isoformat():
            g = {"first": g.get("first") or today.isoformat(),
                 "last": today.isoformat(), "reads": int(g.get("reads") or 0) + 1}
        i["gone"] = g
        if g["reads"] >= GONE_CONFIRM:
            out.append(i)
        else:
            noted += 1
            keep.append(i)
    if out:
        entry["inspections"] = keep
        entry["withdrawn"] = (entry.get("withdrawn") or []) + out
    return noted, len(out)


# 2026-12-29: provider 932097. We held a Self-Report visit of 2026-08-17
# (2026-I-NYCDOH-071411) as "Violations Found" with two items Not Corrected.
# The state's history page now lists that same visit with "Violations found:
# No" and its checklist carries no item. The re-read kept what we held, because
# a read that yields no item changes nothing (that rule protects a held record
# from a page that failed to load). So the two items stayed on our page as
# open, under a later clean inspection, for good.
#
# The history page saying "No" is the state's own statement about the visit,
# not a missing page. When it says so AND the checklist was read and carries no
# item, the visit is noted; when a second read on a later day agrees, the items
# are moved off the visit into "retracted" (kept, never published) and the
# visit reads "No Violations Found". If the state lists violations again in
# between, the note is dropped.
NOCITE_CONFIRM = 2


def _nocite_pending(entry, today):
    """Holds a visit the state listed without violations once, not yet read again today."""
    return any((i.get("no_cite") or {}).get("last", "9") < today.isoformat()
               for i in ((entry or {}).get("inspections") or []))


def _note_no_cite(insp, today):
    """The state lists this held, cited visit with no violations and no item.
    -> "noted" on the first such read, "retracted" when a later day confirms it."""
    g = dict(insp.get("no_cite") or {})
    if g.get("last") != today.isoformat():
        g = {"first": g.get("first") or today.isoformat(),
             "last": today.isoformat(), "reads": int(g.get("reads") or 0) + 1}
    insp["no_cite"] = g
    if g["reads"] < NOCITE_CONFIRM:
        return "noted"
    insp["retracted"] = {"on": today.isoformat(), "first_seen": g["first"],
                         "result": insp.get("result"),
                         "items": insp.get("violations") or []}
    insp["violations"] = []
    insp["result"] = "No Violations Found"
    insp["had_violation"] = False
    insp["status_checked"] = today.isoformat()
    for k in ("no_cite", "not_itemized", "itemize_checked", "details_pending", "not_listed"):
        insp.pop(k, None)
    return "retracted"


# The old app was last readable on this day (the crawler moved to the new app
# on 2026-09-10). Its flag cannot be about a visit posted after it.
OLD_FLAG_LAST_READ = "2026-09-10"


def _flag_open(entry):
    """Still counted from the old app's flag, and that flag says uncorrected."""
    return bool(entry and entry.get("uncorrected") is not None
                and entry.get("open_basis") != "derived_v2"
                and (entry.get("open_count") or 0) > 0)


def _window_years(today):
    return [str(y) for y in range(today.year - HISTORY_YEARS, today.year)]


def _parse_history_v2(page):
    """Visit list from GetInspectionHistory: [{date,type,id,found,chk_id}].
    Each visit's checklist LINK precedes its field block, but a naive
    split-after-link put the NEXT link inside the current segment and paired
    every visit with its neighbor's checklist (caught by the fixture tests:
    "August's" checklist contained June's items). Pair by position instead:
    link k opens segment k; fields inside segment k belong with link k."""
    links = [(m.start(), m.group(1))
             for m in _re.finditer(r'inspectionId=(\d+)', page)]
    visits = []
    for k, (pos, chk_id) in enumerate(links):
        end = links[k + 1][0] if k + 1 < len(links) else len(page)
        p = _piped(page[pos:end])
        d = _re.search(r"Inspection Date:\|?(\d{2}/\d{2}/\d{4})", p)
        if not d:
            continue
        f = _re.search(r"Violations found:\|?\s*(Yes|No)", p, _re.I)
        ty = _re.search(r"Inspection Type:\|([^|]{3,60})\|", p)
        iid = _re.search(r"Inspection ID:\|?\|?([0-9A-Z-]{6,40})\|", p)
        mm, dd, yy = d.group(1).split("/")
        visits.append({"date": f"{yy}-{mm}-{dd}",
                       "type": (ty.group(1).strip() if ty else ""),
                       "id": (iid.group(1) if iid else ""),
                       "found": bool(f and f.group(1).lower() == "yes"),
                       "chk_id": chk_id})
    return visits

_CODE_RE = _re.compile(r"^\d{3}\.\d+")

# 2026-12-24. For some visits the state's page says "Checklist items were not
# found for this inspection." and prints no grid and no Inspection ID, but it
# still prints the "Summary of Violations" with every cited item and its
# status. The slice below is keyed on the Inspection ID, so those pages came
# back empty: the visit was stored as "not itemized" for good, and an item we
# already held as uncorrected could never be read again. Read at the state
# that day: 25 of 25 sampled visits we held as "not itemized" carry items
# there (7 on a page of this kind), 5 of them with an item Not Corrected.
NO_GRID_MARK = "Checklist items were not found"
SUMMARY_MARK = "Summary of Violations"


def _us_date(iso):
    y, m, d = (iso or "").split("-")
    return f"{m}/{d}/{y}"


def _summary_segment(page, date=None):
    """The Summary of Violations on a page with no grid. The page was opened
    for one visit, so the summary is that visit's; it is still used only when
    every "Date Cited" in it is one date, and the visit's own when we know it."""
    at = page.find(SUMMARY_MARK)
    if NO_GRID_MARK not in page or at < 0:
        return ""
    seg = page[at:]
    cited = set(_re.findall(r"Date Cited\|(\d{2}/\d{2}/\d{4})", _piped(seg)))
    if len(cited) != 1:
        return ""
    if date and cited != {_us_date(date)}:
        return ""
    return seg


def _checklist_segment(page, want_id, date=None):
    """The checklist page carries EVERY visit's checklist; slice out the one
    whose Inspection ID matches, so items are never attributed across visits
    (a blended parse pinned June's items on August in testing). A page with no
    grid at all carries no Inspection ID: see _summary_segment."""
    if not want_id:
        return _summary_segment(page, date) or page
    marks = [m.start() for m in _re.finditer(r"Inspection ID:", page)]
    for idx, start in enumerate(marks):
        end = marks[idx + 1] if idx + 1 < len(marks) else len(page)
        if want_id in page[start:start + 400]:
            return page[start:end]
    if not marks:
        return _summary_segment(page, date)
    return ""


def _page_inspection_id(page):
    """The Inspection ID a checklist page was opened for, when it prints one."""
    ids = set(_re.findall(r"Inspection ID:\|?\|?([0-9A-Z-]{6,40})\|", _piped(page)))
    return ids.pop() if len(ids) == 1 else ""

_CHK_LABELS = ("Date Cited", "Regulation", "Regulation Description",
               "Compliance Status", "Corrected on-Site?", "Corrected on-Site")

def _parse_violation_blocks(seg):
    """The authoritative violations parse. Each cited violation appears on the
    checklist page as a labeled block:
      Regulation | <code> | Regulation Description | <rule text>
      | Compliance Status | <the state's own word, e.g. Corrected/Not Corrected>
      | Corrected on-Site? | <Y/N>
    Returns [(code, desc, state_status_word, corrected_onsite)]. The same data
    also renders as an unlabeled table above the blocks; only the blocks are
    read (label-keyed, so a column reorder cannot silently shift fields \u2014 an
    earlier positional parse published our derived "Not Corrected" where the
    state's own word was "Corrected")."""
    toks = [t.strip() for t in _piped(seg).split("|")]
    out, i = [], 0
    while i < len(toks) - 1:
        if toks[i] == "Regulation" and _CODE_RE.match(toks[i + 1]) and len(toks[i + 1]) < 40:
            code, desc, word, onsite = toks[i + 1], "", "", None
            j = i + 2
            while j < len(toks) - 1 and toks[j] not in ("Regulation", "Date Cited"):
                nxt = toks[j + 1]
                if toks[j] == "Regulation Description" and nxt not in _CHK_LABELS:
                    desc = nxt
                elif toks[j] == "Compliance Status" and nxt not in _CHK_LABELS:
                    word = nxt
                elif toks[j].startswith("Corrected on-Site") and nxt not in _CHK_LABELS:
                    onsite = nxt.upper() in ("Y", "YES")
                j += 1
            out.append((code, desc, word, onsite))
            i = j
        else:
            i += 1
    return out

def _parse_checklist_v2(page):
    """Fallback/liveness parse of the full checklist markup (the compliance
    grid plus the violations table) -> [(code, text, mark, corrected_onsite)].
    Grid rows put the requirement text BEFORE the code; table rows put it
    after \u2014 so try forward first, then back, skipping every label cell.
    Violations themselves come from _parse_violation_blocks; this exists so
    the canary can prove the page still parses and as a last-resort source
    when a segment carries no labeled blocks."""
    p = _piped(page)
    toks = [t.strip() for t in p.split("|")]
    items = []
    def _is_text(t):
        return (len(t) > 15 and not _CODE_RE.match(t) and t not in _CHK_LABELS
                and not t.startswith("Y-Compliant"))
    for i, t in enumerate(toks):
        if _CODE_RE.match(t) and len(t) < 40:
            status, corrected, status_at = "", None, None
            for j in range(i + 1, min(i + 6, len(toks))):
                tj = toks[j].upper().replace("\u2011", "-")
                if tj in ("Y", "N", "N/A", "N/O", "P/V"):
                    status, status_at = tj, j
                    for k in range(j + 1, min(j + 4, len(toks))):
                        if toks[k] in ("Yes", "No"):
                            corrected = toks[k] == "Yes"
                            break
                    break
            if not status:
                continue
            desc = ""
            for j in range(i + 1, status_at):
                if _is_text(toks[j]):
                    desc = toks[j]
                    break
            if not desc:
                for j in range(i - 1, max(i - 14, -1), -1):
                    if _is_text(toks[j]):
                        desc = toks[j]
                        break
            items.append((t, desc, status, corrected))
    return items

def _parse_slots_v2(page):
    """Capacity & open slots: self-reported, refreshed daily by the state.
    {total, capacity, as_of, groups:[{group, slots, capacity}]}"""
    p = _piped(page)
    out = {}
    m = _re.search(r"There are\|(\d+)\|open slots", p)
    if m:
        out["total"] = int(m.group(1))
    m = _re.search(r"self-reported to OCFS on\|?\s*(\d{1,2}/\d{1,2}/\d{4})", p)
    if m:
        mm, dd, yy = m.group(1).split("/")
        out["as_of"] = f"{yy}-{int(mm):02d}-{int(dd):02d}"
    # Walk the table as tokens: consecutive rows share their delimiter, so
    # a consuming regex silently dropped every second row (the "6 Weeks to
    # 12 Years" served-range row was lost that way).
    toks = [t.strip() for t in p.split("|")]
    groups = []
    try:
        i = toks.index("Age Group") + 3   # skip the header triplet
    except ValueError:
        i = len(toks)
    _val = ("Not Available", "Slots Available (contact program)")
    while i + 2 < len(toks):
        g, slots, cap = toks[i], toks[i + 1], toks[i + 2]
        if not (slots.isdigit() or slots in _val) or not (cap.isdigit() or cap in _val):
            break
        if g.lower() == "totals":
            if slots.isdigit():
                out["total"] = int(slots)
            if cap.isdigit():
                out["capacity"] = int(cap)
            break
        groups.append({"group": g,
                       "slots": int(slots) if slots.isdigit() else None,
                       "capacity": int(cap) if cap.isdigit() else None})
        i += 3
    if groups:
        out["groups"] = groups
        served = age_range_served(groups)
        if served:
            out["age_served"] = served
    return out or None

_RANGE_RE = _re.compile(r"^(\d+)\s*(Week|Month|Year)s?\s+to\s+(\d+)\s*(Week|Month|Year)s?$", _re.I)
def _months(n, unit):
    u = unit.lower()
    return n * 12 if u == "year" else (n if u == "month" else max(round(n / 4.345), 1))

def age_range_served(groups):
    """The overall served-age row (e.g. "6 Weeks to 12 Years") — distinct
    from regulatory sub-bands like "Under 2 years". Returns the state's own
    label verbatim plus derived month bounds, for age filtering."""
    for g in groups:
        m = _RANGE_RE.match(g.get("group") or "")
        if m:
            lo = _months(int(m.group(1)), m.group(2))
            hi = _months(int(m.group(3)), m.group(4))
            return {"label": g["group"], "min_months": lo, "max_months": hi}
    return None

def _parse_hours_v2(page):
    """Schedule & rates: traditional-hours flags, the provider's posted
    per-day hours, and whether rates are posted. The hours table is NOT in
    the rendered markup — the page ships it as JSON in a script tag
    (allHoursData) and renders client-side, so a text-level parse sees only
    the empty table headers (that misread called a provider's posted
    Mon-Fri 8-7 schedule "empty" in review)."""
    p = _piped(page)
    out = {}
    m = _re.search(r"Traditional Hours:\|(Yes|No)", p)
    if m:
        out["traditional"] = m.group(1) == "Yes"
    m = _re.search(r"Non-Traditional Hours:\|(Yes|No)", p)
    if m:
        out["nontraditional"] = m.group(1) == "Yes"
    out["rates_posted"] = "not available" not in p.lower()
    m = _re.search(r"self-reported to OCFS on\|?\s*(\d{1,2}/\d{1,2}/\d{4})", p)
    if m:
        mm, dd, yy = m.group(1).split("/")
        out["as_of"] = f"{yy}-{int(mm):02d}-{int(dd):02d}"
    m = _re.search(r"allHoursData\s*=\s*(\[.*?\])\s*;", page, _re.S)
    if m:
        try:
            rows = []
            for block in json.loads(m.group(1)):
                for h in (block.get("Hours") or []):
                    rows.append({"day": h.get("Day"), "start": h.get("StartTime"),
                                 "end": h.get("EndTime"),
                                 "type": block.get("Type")})
            if rows:
                out["schedule"] = rows
        except ValueError:
            pass
    return out or None

def _parse_complaints_v2(page):
    p = _piped(page)
    if "no complaint history" in p.lower():
        return {"count": 0}
    dates = _re.findall(r"(\d{2}/\d{2}/\d{4})", p)
    return {"count": max(len(dates), 1) if dates else None}

# A provider's complaint inspections are read when the provider is crawled, and a
# provider is crawled once per refresh window. On a day when few are due the
# crawl ends early while thousands of complaint pages are still unread
# (2026-12-27: 15 due, 3,821 unread). A short queue is filled up to this many
# providers from the unread ones. 0 turns it off.
COMPLAINT_TOPUP = int(os.environ.get("OCFS_COMPLAINT_TOPUP", "300"))


def _complaint_topup(due, all_fids, cache, fill_to):
    """Providers to add to a short crawl queue: already crawled once, complaint
    page never read, not already due; the longest-unread first. Empty when the
    queue already holds `fill_to` or more."""
    room = fill_to - len(due)
    if room <= 0:
        return []
    have = set(due)
    unread = [f for f in all_fids
              if f not in have
              and (cache.get(f) or {}).get("fetched_at")
              and not (cache.get(f) or {}).get("complaints_read")]
    unread.sort(key=lambda f: (cache[f].get("fetched_at") or "", f))
    return unread[:room]


# 2026-12-31: an item the state has since marked Corrected stayed "Not
# Corrected" here until the provider's turn in the refresh window came round,
# up to 14 days (match check 2026-12-31, provider 938874: read Not Corrected
# on 12-29, Corrected at the state on 12-31). 603 listed providers held such
# an item that day. Room left in a short queue after the complaint top-up goes
# to them once their last read is this many days old. 0 turns it off.
OPEN_REREAD_DAYS = int(os.environ.get("OCFS_OPEN_REREAD_DAYS", "3"))


def _open_topup(due, all_fids, cache, fill_to, min_days, now=None):
    """Providers to add to a short crawl queue: holding an uncorrected item,
    last read `min_days` or more days ago, not already due; the longest-unread
    first. Empty when the queue already holds `fill_to` or more."""
    room = fill_to - len(due)
    if min_days <= 0 or room <= 0:
        return []
    now = now or _dt.datetime.now(_dt.timezone.utc)
    cutoff = (now - _dt.timedelta(days=min_days)).isoformat()
    have = set(due)
    held = [f for f in all_fids
            if f not in have
            and "" < ((cache.get(f) or {}).get("fetched_at") or "") < cutoff
            and any(_open_items(i) for i in (cache[f].get("inspections") or []))]
    held.sort(key=lambda f: (cache[f].get("fetched_at") or "", f))
    return held[:room]


def scrape_profiles(limit=None, delay=2.0, checklist_budget=2500,
                    refresh_days=None, time_budget_min=None, workers=1):
    cache = {}
    if os.path.exists(PROFILE_CACHE):
        cache = json.load(open(PROFILE_CACHE, encoding="utf-8"))
    registry = {}
    if os.path.exists(OUT):
        registry = json.load(open(OUT, encoding="utf-8"))
    fids = []
    rec_of = {}
    for rec in registry.values():
        fid = "".join(c for c in str(rec.get("facility_id") or "") if c.isdigit())
        if fid and (rec.get("program_type") in ("FDC", "GFDC")):
            fids.append(fid)
            rec_of[fid] = rec
    if refresh_days:
        # Providers crawled inside the window are not due — steady-state
        # nights only touch the stale slice instead of the whole fleet.
        cutoff = (_dt.datetime.now(_dt.timezone.utc)
                  - _dt.timedelta(days=refresh_days)).isoformat()
        total_known = len(fids)
        _all_fids = list(fids)
        _tq = _today()
        suspects = {f for f in fids if _suspect_empty(cache.get(f), rec_of.get(f), _tq)}
        # Once per provider: an uncorrected item never read again jumps the
        # window. After that crawl it is re-read on the normal cadence.
        stale_open = {f for f in fids
                      if _unchecked_open(cache.get(f))
                      and not ((cache.get(f) or {}).get("status_recheck")
                               and (cache.get(f) or {}).get("complaints_read"))}
        # Once per provider: a row an earlier crawler marked "not itemized".
        # And a visit seen missing once is looked for again the next day.
        unitemized = {f for f in fids if _itemize_unchecked(cache.get(f))}
        gone_once = {f for f in fids if _gone_pending(cache.get(f), _tq)}
        # Once per provider: a held uncorrected item that an earlier re-read left
        # untouched (the read yielded no item) is read again under the rule above.
        nocite_once = {f for f in fids if _nocite_pending(cache.get(f), _tq)
                       or (_unchecked_open(cache.get(f))
                           and not (cache.get(f) or {}).get("nocite_recheck"))}
        on_flag = {f for f in fids
                   if _flag_open(cache.get(f))
                   and not (cache.get(f) or {}).get("detail_recheck")}
        fids = [f for f in fids
                if ((cache.get(f) or {}).get("fetched_at") or "") < cutoff
                or f in suspects or f in stale_open or f in on_flag
                or f in unitemized or f in gone_once or f in nocite_once]
        print(f"due for crawl: {len(fids)} of {total_known} "
              f"(refresh window {refresh_days}d; {len(suspects)} hold a blank recent "
              f"year on one read and are re-read now)")
        print(f"uncorrected items never read again: {len(stale_open)} providers "
              f"are crawled now for the state's current status")
        print(f"old uncorrected flag: {len(on_flag)} providers still counted from it "
              f"are crawled now, every year in the window")
        print(f"stored as not itemized and never asked again: {len(unitemized)} providers "
              f"are crawled now; {len(gone_once)} hold a visit the state did not list "
              f"last time and are read again")
        print(f"listed without violations last time: {len(nocite_once)} providers hold a "
              f"cited visit the state showed with none and are read again")
        _extra = _complaint_topup(fids, _all_fids, cache, COMPLAINT_TOPUP)
        fids += _extra
        print(f"complaint page top-up: {len(_extra)} providers whose complaint page "
              f"was never read are added to this run (a queue under {COMPLAINT_TOPUP} "
              f"is filled to it)")
        _open_extra = _open_topup(fids, _all_fids, cache, COMPLAINT_TOPUP, OPEN_REREAD_DAYS)
        fids += _open_extra
        print(f"open item top-up: {len(_open_extra)} providers holding an uncorrected item, "
              f"last read {OPEN_REREAD_DAYS} or more days ago, are added to this run")
    # new/never-crawled first, then stalest
    def prio(f):
        e = cache.get(f) or {}
        return (0 if not e.get("fetched_at") else 1, e.get("fetched_at") or "")
    fids.sort(key=prio)
    if limit:
        fids = fids[:limit]
    import copy
    import threading
    from concurrent.futures import ThreadPoolExecutor, as_completed
    done = errors = new_visits = 0
    _bud_lock = threading.Lock()
    _bud = {"used": 0}
    _yr = {"read": 0, "failed": 0}
    _st = {"reread": 0, "cleared": 0, "filled": 0, "ni_read": 0, "ni_filled": 0,
           "cmp_rows": 0, "cmp_new": 0, "gone_once": 0, "withdrawn": 0,
              "nocite_once": 0, "retracted": 0}

    def _chk_allow():
        # Checklist budget shared across workers; check-and-take under a lock.
        with _bud_lock:
            if _bud["used"] < checklist_budget:
                _bud["used"] += 1
                return True
            return False

    def _crawl_one(fid):
        """Fetch one provider completely. Runs on a worker thread: touches no
        shared state (the prior entry arrives as a copy, checklist pages are
        cached per provider, the budget is taken through _chk_allow) and
        keeps the full per-request politeness delay per worker."""
        entry = copy.deepcopy(cache.get(fid) or {"inspections": []})
        nv = 0
        _chk_local = {}
        info = _parse_info_v2(_get_page(INFO_TMPL.format(fid)))
        time.sleep(delay)
        _hpage = _get_page(HIST_TMPL.format(fid))
        visits = _parse_history_v2(_hpage)
        # The state's own history page gave neither a visit nor its "no
        # inspection history" sentence: its app errored for this provider.
        # Keep what we hold and say so on the record instead of reading the
        # error page as "never inspected".
        if not visits and NO_HISTORY_MARK not in _hpage.lower():
            entry["history_unreadable"] = _today().isoformat()
        else:
            entry.pop("history_unreadable", None)
        time.sleep(delay)
        # Prior years live on their own pages (see HISTORY_YEARS). A year whose
        # page cannot be read stays due and is tried again next crawl; it never
        # fails the provider, whose current-year history is already in hand.
        today = _today()
        this_year = str(today.year)
        yr = {"read": 0, "failed": 0}
        years_ok = []
        years_blank = set()
        _due = _years_due(entry, today)
        for y in _due:
            try:
                _ypage = _get_page(YEAR_TMPL.format(fid, y))
                _yvis = _parse_history_v2(_ypage)
                if not _yvis and NO_HISTORY_MARK not in _ypage.lower():
                    raise ValueError("year page carries neither a visit nor the "
                                     "state's no-history sentence")
                if not any(v["date"].startswith(str(y)) for v in _yvis):
                    years_blank.add(y)
                visits += _yvis
                years_ok.append(y)
                yr["read"] += 1
            except Exception:
                yr["failed"] += 1
            time.sleep(delay)
        # A visit left without its detail (the checklist budget ran out, or the
        # page failed) is fetched again instead of staying blank for good.
        # Only visits this crawl can see again are reopened; one on a page not
        # read this time is kept as it is.
        _seen_now = {v["id"] for v in visits if v["id"]}
        # A cited visit held with no item list (see _needs_detail) is fetched
        # the same way. It was stored by the crawler before this one.
        refill = {i.get("id") for i in entry.get("inspections", [])
                  if i.get("id") and _needs_detail(i) and i.get("id") in _seen_now}
        pending = {i.get("id") for i in entry.get("inspections", [])
                   if i.get("id") and i.get("details_pending") and i.get("id") in _seen_now}
        pending |= refill
        entry["inspections"] = [i for i in entry.get("inspections", [])
                                if not (i.get("id") and i.get("id") in pending)]
        known = {i.get("id") for i in entry.get("inspections", []) if i.get("id")}
        seen_noid = {(i.get("date"), i.get("type")) for i in entry.get("inspections", [])
                     if not i.get("id")}
        years_pending = set()
        recheck = {i["id"]: i for i in entry.get("inspections", [])
                   if i.get("id") and i["id"] in _seen_now
                   and (_open_items(i) or _itemize_due(i, today))}
        st = {"reread": 0, "cleared": 0, "filled": 0, "ni_read": 0, "ni_filled": 0,
              "cmp_rows": 0, "cmp_new": 0, "gone_once": 0, "withdrawn": 0,
              "nocite_once": 0, "retracted": 0}
        for v in visits:
            if v["id"] and v["id"] in known:
                # Held already. If it carries an uncorrected item, ask the state
                # what that item's status is today. A failed or empty read, or
                # no budget, leaves the held detail exactly as it was.
                old = recheck.pop(v["id"], None)
                if old is not None and v["chk_id"] and _chk_allow():
                    try:
                        _chk_page = _chk_local.get(v["chk_id"])
                        if _chk_page is None:
                            _chk_page = _get_page(CHK_TMPL.format(v["chk_id"], fid))
                            _chk_local[v["chk_id"]] = _chk_page
                        time.sleep(delay)
                        _was_ni = _unitemized(old)
                        _blocks = _parse_violation_blocks(
                            _checklist_segment(_chk_page, v["id"], v["date"]))
                        cleared = _apply_status_reread(old, _blocks, today)
                        if _blocks or v["found"]:
                            old.pop("no_cite", None)
                        elif _open_items(old):
                            # The history page says this visit found nothing and
                            # the checklist, read just now, carries no item.
                            _nc = _note_no_cite(old, today)
                            st["nocite_once" if _nc == "noted" else "retracted"] += 1
                        if _was_ni:
                            # Asked again. Still nothing: the stamp spaces out
                            # the next ask. Items: the row is itemized now.
                            old["itemize_checked"] = today.isoformat()
                            st["ni_read"] += 1
                            st["ni_filled"] += 1 if cleared is not None else 0
                        elif cleared is not None:
                            st["reread"] += 1
                            st["cleared"] += cleared
                    except Exception:
                        pass
                continue
            if not v["id"]:
                if (v["date"], v["type"]) in seen_noid:
                    continue
                seen_noid.add((v["date"], v["type"]))
            else:
                known.add(v["id"])      # each year's page repeats the newest visit
            prior_year = not v["date"].startswith(this_year)
            old_visit = v["id"] in refill
            insp = {"date": v["date"], "type": v["type"], "id": v["id"],
                    "result": "Violations Found" if v["found"] else "No Violations Found",
                    "had_violation": v["found"], "violations": []}
            if v["found"] and v["chk_id"] and _chk_allow():
                try:
                    # The page itemizes only the visit it was opened for,
                    # so every cited visit gets its own fetch (keyed by
                    # chk_id — a provider-level cache starved all but the
                    # newest cited visit into "not_itemized").
                    _chk_page = _chk_local.get(v["chk_id"])
                    if _chk_page is None:
                        _chk_page = _get_page(CHK_TMPL.format(v["chk_id"], fid))
                        _chk_local[v["chk_id"]] = _chk_page
                    seg = _checklist_segment(_chk_page, v["id"], v["date"])
                    time.sleep(delay)
                    # Labeled per-violation blocks carry the state's own
                    # published status word — use it verbatim, never a
                    # derived stand-in for it.
                    for code, desc, word, onsite in _parse_violation_blocks(seg):
                        insp["violations"].append({
                            "code": code, "desc": desc,
                            "status": ("Corrected on-Site" if onsite
                                       else (word or "Not Corrected"))})
                    if insp["violations"]:
                        # The state's own words, as of today.
                        insp["status_checked"] = today.isoformat()
                    # The fallback below DERIVES "Not Corrected" from a grid
                    # mark. For a visit from an earlier year that would call a
                    # long-settled citation open today, so earlier years take
                    # the state's own status word or nothing.
                    # The same holds for a visit we have held for months and
                    # are only now itemizing.
                    if not insp["violations"] and not prior_year and not old_visit:
                        for code, desc, stat, corrected in _parse_checklist_v2(seg):
                            if stat == "N":
                                insp["violations"].append({
                                    "code": code, "desc": desc,
                                    "status": "Corrected on-Site" if corrected else "Not Corrected"})
                            elif stat == "P/V":
                                insp["violations"].append({
                                    "code": code, "desc": desc,
                                    "status": "Prior Violation - observed again"})
                except Exception:
                    insp["details_pending"] = True
            elif v["found"]:
                insp["details_pending"] = True
            if v["found"] and not insp["violations"] and not insp.get("details_pending"):
                # The state's checklist is officially "a partial list";
                # this visit's citation isn't itemized in it.
                insp["not_itemized"] = True
                insp["itemize_checked"] = today.isoformat()
            if insp.get("details_pending"):
                years_pending.add(v["date"][:4])
            entry["inspections"].append(insp)
            if old_visit:
                st["filled"] += 1 if insp["violations"] else 0
            else:
                nv += 1
        # Complaint inspections live on their own page (see CMP_YEAR_TMPL):
        # this year's on the default page, an earlier year's on that year's,
        # read whenever that year's history page is.
        _cmp_seen, _cmp_dates, _cmp_ok = set(), set(), False
        _cmp_page = None

        def _get_chk(chk_id):
            page = _chk_local.get(chk_id)
            if page is None:
                page = _get_page(CHK_TMPL.format(chk_id, fid))
                _chk_local[chk_id] = page
                time.sleep(delay)
            return page

        for y in [None] + list(_due):
            try:
                _cp = _get_page(CMP_TMPL.format(fid) if y is None
                                else CMP_YEAR_TMPL.format(fid, y))
                time.sleep(delay)
                _rows = _parse_complaint_visits(_cp)
                if not _rows and NO_COMPLAINT_MARK not in _cp.lower():
                    raise ValueError("complaint page carries neither a complaint "
                                     "nor the state's no-complaint sentence")
            except Exception:
                continue
            if y is None:
                _cmp_page, _cmp_ok = _cp, True
            _cmp_dates |= _complaint_dates(_cp)
            _m = _merge_complaint_visits(entry, _rows, today, _get_chk, _chk_allow)
            _cmp_seen |= _m["seen"]
            st["cmp_rows"] += len(_rows)
            st["reread"] += _m["reread"]
            st["cleared"] += _m["cleared"]
            st["filled"] += _m["itemized"]
            nv += _m["new"]
            st["cmp_new"] += _m["new"]
        if _cmp_ok:
            entry["complaints_read"] = today.isoformat()
        # A held cited visit with no item list that a page read just now does
        # not list: the state no longer publishes it. Say so on the row, so the
        # year stops being asked for on its account. Nothing is removed.
        _read_ok = {str(y) for y in years_ok}
        if not entry.get("history_unreadable"):
            _read_ok.add(this_year)
        for i in entry["inspections"]:
            if (i.get("id") and _lacks_detail(i) and not i.get("not_listed")
                    and i["id"] not in _seen_now and i["id"] not in _cmp_seen
                    and not _is_complaint(i)
                    and (i.get("date") or "")[:4] in _read_ok):
                i["not_listed"] = today.isoformat()
        # A visit of this year on neither page, on a read where both pages
        # answered properly (see GONE_CONFIRM).
        if not entry.get("history_unreadable") and _cmp_ok:
            _g1, _g2 = _note_gone(entry, this_year, _seen_now | _cmp_seen,
                                  _cmp_dates, today)
            st["gone_once"] += _g1
            st["withdrawn"] += _g2
        # A year counts as read only when every cited visit in it has its
        # detail; otherwise it stays due and the pending visits are retried.
        if years_ok:
            hy = dict(entry.get("hist_years") or {})
            he = dict(entry.get("hist_empty") or {})
            for y in years_ok:
                if str(y) in years_pending:
                    continue
                if y in years_blank and not _holds_year(entry, y):
                    # A second empty read counts only on a later day than the first.
                    if hy.get(str(y)) != today.isoformat():
                        he[str(y)] = _empty_reads(entry, y) + 1
                else:
                    he.pop(str(y), None)
                hy[str(y)] = today.isoformat()
            entry["hist_years"] = hy
            if he:
                entry["hist_empty"] = he
            else:
                entry.pop("hist_empty", None)
        entry["inspections"].sort(key=lambda i: i.get("date") or "", reverse=True)
        entry["last_inspection"] = (entry["inspections"][0]["date"]
                                    if entry["inspections"] else None)
        # Legacy basis preserved: entries crawled from the OLD app carry
        # the STATE'S OWN per-violation statuses and uncorrected total —
        # never overwrite the state's last published word with our
        # derivation (mixing the two taxonomies overstated one test
        # provider 5 -> 10). Derivation applies only where no legacy
        # basis exists (post-Aug-2026 providers).
        has_legacy = bool(entry.get("uncorrected") is not None
                          and entry.get("open_basis") != "derived_v2")
        entry["status_recheck"] = today.isoformat()
        entry["nocite_recheck"] = today.isoformat()   # read under the NOCITE rule at least once
        # The old app's total is its word on the day that app was last read
        # (September 2026 at the latest). Once every uncorrected item we hold
        # has been read again from the state's current page, the items carry
        # the state's own current words and the count comes from them.
        entry["detail_recheck"] = today.isoformat()
        if has_legacy and not _unchecked_open(entry):
            if not _flag_open(entry):
                # The flag says none uncorrected. Items carrying the state's
                # own current words are the better count as soon as one exists.
                if any(i.get("status_checked") for i in entry["inspections"]):
                    has_legacy = False
            else:
                # The flag says uncorrected. It is retired only when this crawl
                # read the current page and every year in the window, and no
                # cited visit is left that could be hiding the item: none still
                # waiting for its list, and none from the old app's time that
                # the state lists without itemizing.
                _full = (not entry.get("history_unreadable") and yr["failed"] == 0
                         and set(_window_years(today)) <= {str(y) for y in years_ok}
                         and not years_pending)
                _blind = any(
                    (_lacks_detail(i) and not i.get("not_listed"))
                    or (i.get("had_violation") and i.get("not_itemized")
                        and (i.get("date") or "") <= OLD_FLAG_LAST_READ)
                    for i in entry["inspections"])
                if _full and not _blind:
                    has_legacy = False
        latest_open = set()
        latest_by_code = {}
        for insp in sorted(entry["inspections"], key=lambda i: i.get("date") or ""):
            for viol in insp.get("violations", []):
                latest_by_code[viol.get("code")] = viol.get("status")
        for code, stat in latest_by_code.items():
            if stat in ("Not Corrected", "Prior Violation - observed again"):
                latest_open.add(code)
        if not has_legacy:
            entry["open_count"] = len(latest_open)
            entry["uncorrected"] = ("None" if not latest_open else
                                    "; ".join(sorted(latest_open)))
            entry["open_basis"] = "derived_v2"   # not a state-published total
        entry.update({k: v for k, v in info.items() if v is not None})
        if _cmp_page is not None:
            entry["complaints"] = _parse_complaints_v2(_cmp_page)
        # Self-reported open slots + hours flags (new in the state's app;
        # each carries its own self-reported as-of date for display).
        try:
            entry["open_slots"] = _parse_slots_v2(_get_page(
                "https://hs.ocfs.ny.gov/dcfs/Search/GetCapacityOpenSlots/" + fid))
            time.sleep(delay)
            entry["hours"] = _parse_hours_v2(_get_page(
                "https://hs.ocfs.ny.gov/dcfs/Search/GetScheduleAndRates/" + fid))
            time.sleep(delay)
        except Exception:
            pass
        entry["fetched_at"] = _now()
        with _bud_lock:
            _yr["read"] += yr["read"]
            _yr["failed"] += yr["failed"]
            for _k in _st:
                _st[_k] += st[_k]
        return entry, nv

    # Wave-based submission: the main thread owns every cache write and
    # save (workers return finished entries), so a periodic snapshot can
    # never serialize an entry mid-mutation; the time budget is checked
    # between waves, overshooting by at most one wave.
    _t0 = time.monotonic()
    idx = 0
    W = max(1, int(workers or 1))
    degraded_from = None
    errors_pre_degrade = 0

    first_error = [None]

    def _absorb(f2, ok_entry, nv2, exc):
        nonlocal done, errors, new_visits
        if exc is not None:
            errors += 1
            if first_error[0] is None:
                first_error[0] = str(exc)
            if errors <= 5:
                print(f"  ! {f2}: {exc}")
            return
        cache[f2] = ok_entry
        done += 1
        new_visits += nv2
        if done and done % 100 == 0:
            json.dump(cache, open(PROFILE_CACHE, "w", encoding="utf-8"), ensure_ascii=False)
            print(f"  ...{done} providers crawled ({new_visits} new visits, "
                  f"{_bud['used']} checklists, {errors} errors)")

    with ThreadPoolExecutor(max_workers=W) as ex:
        while idx < len(fids):
            # 2026-12-21: one run's machine could not reach the state at all
            # (every request timed out while the site answered others in 0.2s).
            # It spent its whole 100 minutes on 70 providers, about 85 seconds
            # of retries each, saved nothing, and held the capture queue for
            # two hours. When nothing has worked and FAIL_FAST providers in a
            # row have failed, stop now and say so; the next run starts clean.
            # Single worker only: with several, the degrade rule below gets
            # its chance first and resets the count for the serial phase.
            if W == 1 and done == 0 and errors >= FAIL_FAST:
                print(f"::error title=OCFS crawl cannot reach the state::the first {errors} "
                      f"providers all failed ({first_error[0]}). Stopped after "
                      f"{(time.monotonic() - _t0) / 60:.0f} minutes instead of spending the "
                      "time budget. Histories are NOT updating on this run.")
                json.dump(cache, open(PROFILE_CACHE, "w", encoding="utf-8"), ensure_ascii=False)
                sys.exit(3)
            if time_budget_min is not None and time.monotonic() - _t0 >= time_budget_min * 60:
                print(f"time budget ({time_budget_min:g}m) reached: {done} crawled, "
                      f"{len(fids) - done - errors} left in the queue for the next run")
                break
            wave = fids[idx: idx + W * 2]
            idx += len(wave)
            if W == 1:
                # Inline serial path: never more than one in-flight request.
                for f2 in wave:
                    try:
                        entry2, nv2 = _crawl_one(f2)
                        _absorb(f2, entry2, nv2, None)
                    except Exception as e:
                        _absorb(f2, None, 0, e)
            else:
                futs = {ex.submit(_crawl_one, f): f for f in wave}
                for fut in as_completed(futs):
                    f2 = futs[fut]
                    try:
                        entry2, nv2 = fut.result()
                        _absorb(f2, entry2, nv2, None)
                    except Exception as e:
                        _absorb(f2, None, 0, e)
            # Adaptive degrade: parallel datacenter traffic can be blocked
            # wholesale by the state's WAF (2026-09-11: 4 workers from a
            # GitHub runner went 0 ok / 456 errors while a serial run from
            # the same infrastructure crawled 754 / 0 hours earlier, and 4
            # concurrent from a residential IP all succeeded). If the early
            # waves are almost all errors while parallel, drop to a single
            # worker and judge the health gate on the serial phase alone.
            # If serial ALSO mass-fails, that is a dead source, not a
            # blocked traffic pattern, and the gate below stays fatal.
            if (degraded_from is None and W > 1 and done + errors >= 16
                    and errors > 0.8 * (done + errors)):
                print(f"::warning title=OCFS crawl degrading::{errors}/{done + errors} "
                      f"early errors with {W} workers - dropping to a single worker")
                degraded_from = W
                W = 1
                errors_pre_degrade = errors
                errors = 0
    chk_used = _bud["used"]
    if degraded_from is not None:
        print(f"(degraded from {degraded_from} workers after {errors_pre_degrade} "
              f"parallel-phase errors; serial phase: {done} ok / {errors} errors)")
    json.dump(cache, open(PROFILE_CACHE, "w", encoding="utf-8"), ensure_ascii=False)
    total = done + errors
    print(f"v2 crawl: {done} ok / {errors} errors of {total} attempted; "
          f"{new_visits} new visits; {chk_used} checklists fetched.")
    _held_open = sum(len(_open_items(i)) for e in cache.values()
                     for i in (e.get("inspections") or []))
    _never = sum(len(_unchecked_open(e)) for e in cache.values())
    print(f"status re-read: {_st['reread']} held visits read again this run, "
          f"{_st['cleared']} items no longer uncorrected at the state; "
          f"{_held_open} items held as uncorrected, on {_never} visits never read again.")
    _crawled = [cache[f] for f in rec_of if f in cache]
    print(f"item lists: {_st['filled']} held cited visits got theirs this run; "
          f"{sum(1 for e in _crawled for i in (e.get('inspections') or []) if _bare_cited(i))} "
          f"still without one; {sum(1 for e in _crawled if _flag_open(e))} providers still "
          f"counted from the old app's uncorrected flag.")
    _ni = [i for e in _crawled for i in (e.get("inspections") or []) if _unitemized(i)]
    print(f"not itemized: {_st['ni_read']} held rows read again this run, "
          f"{_st['ni_filled']} got their items; {len(_ni)} still stored that way, "
          f"{sum(1 for i in _ni if not i.get('itemize_checked'))} of them never asked again.")
    print(f"complaint visits: {_st['cmp_rows']} listed on the state's complaint pages read "
          f"this run, {_st['cmp_new']} new here; "
          f"{sum(1 for e in _crawled for i in (e.get('inspections') or []) if _is_complaint(i))} "
          f"held; {sum(1 for e in _crawled if not e.get('complaints_read'))} providers' "
          f"complaint page not read yet.")
    print(f"citations removed by the state: {_st['retracted']} held visits now read "
          f"'No Violations Found' (their items moved off) this run, "
          f"{_st['nocite_once']} seen that way once; "
          f"{sum(1 for e in _crawled for i in (e.get('inspections') or []) if i.get('retracted'))} "
          f"held with items moved off.")
    print(f"withdrawn by the state: {_st['withdrawn']} visits moved off this run, "
          f"{_st['gone_once']} seen missing once; "
          f"{sum(len(e.get('withdrawn') or []) for e in _crawled)} held as withdrawn.")
    # Coverage of the prior-year window, counted over the whole cache so the
    # number is the state of the data, not of this run.
    _tdy = _today()
    _with = [e for e in cache.values() if e.get("inspections")]
    _prior = range(_tdy.year - HISTORY_YEARS, _tdy.year)
    _full = sum(1 for e in _with
                if all(str(y) in (e.get("hist_years") or {}) for y in _prior))
    _unconf = sum(1 for e in _with for y in _prior
                  if str(y) in (e.get("hist_years") or {}) and _year_unconfirmed(e, y))
    _cur_only = sum(1 for e in _with
                    if min(i.get("date") or "9" for i in e["inspections"]) >= str(_tdy.year))
    print(f"prior-year history: {_yr['read']} year pages read, {_yr['failed']} failed this run; "
          f"{_full} of {len(_with)} providers hold all {HISTORY_YEARS} prior years; "
          f"{_cur_only} hold no visit before {_tdy.year}; "
          f"{_unconf} blank years wait for a second read; "
          f"{sum(1 for e in cache.values() if e.get('history_unreadable'))} providers' "
          f"state history page did not load.")
    if _yr["read"] + _yr["failed"] >= 20 and _yr["failed"] > 0.5 * (_yr["read"] + _yr["failed"]):
        print(f"::error title=OCFS per-year history failing::{_yr['failed']} of "
              f"{_yr['read'] + _yr['failed']} per-year pages failed. Earlier years are NOT filling in.")
        sys.exit(3)
    # The state's error page comes back HTTP 200, so a day when its app is down
    # looks like a clean crawl of programs with no history. Count it and stop.
    _unread_now = sum(1 for f in fids if (cache.get(f) or {}).get("history_unreadable")
                      == _tdy.isoformat() and ((cache.get(f) or {}).get("fetched_at") or "")[:10]
                      >= _tdy.isoformat())
    if total >= 20 and _unread_now > 0.5 * total:
        print(f"::error title=OCFS history pages erroring::{_unread_now} of {total} providers "
              "crawled got the state's error page instead of a history. Histories are NOT updating.")
        sys.exit(3)
    # Crawl-health gate: mass failure must be LOUD (the Aug-12 route move
    # 404ed every fetch for a month in silence).
    if total >= 20 and errors > 0.5 * total:
        print(f"::error title=OCFS crawl failing::{errors}/{total} profile fetches failed — "
              "the OCFS app has likely moved again. Histories are NOT updating.")
        sys.exit(3)
    return done


# ---- Raw-record minting (restored 2026-09-12) ----------------------------
# The crawler-v2 rewrite (PR #97) silently dropped mint_missing_homebased
# and its helpers while replacing the adjacent v1 parser. The registry step
# was not marked required, so every run since printed a NameError and went
# green with stale registry data — exactly the silent-failure class the
# gates exist to prevent. Restored verbatim from cf4dca8c60e; the step is
# now required and a lint test fails on any undefined name.
SRC_DIR = os.path.normpath(os.path.join(HERE, "..", "data", "processed", "facilities"))

_BORO_FROM_COUNTY = {"Bronx": "Bronx", "Brooklyn": "Brooklyn", "Kings": "Brooklyn",
                     "Manhattan": "Manhattan", "New York": "Manhattan",
                     "Queens": "Queens", "Richmond": "Staten Island",
                     "Staten Island": "Staten Island"}

_TYPE_MAP = {
    "GFDC": ("grou", "group_home_care", "Group Family Day Care Home"),
    "FDC": ("home", "home_daycare", "Family Day Care Home"),
}

def _slug(text):
    import re as _re2
    t = _re2.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return _re2.sub(r"-{2,}", "-", t) or "x"

def mint_missing_homebased(registry):
    existing = set()
    for fn in os.listdir(SRC_DIR):
        if not (fn.startswith("grou-") or fn.startswith("home-")) or not fn.endswith(".json"):
            continue
        try:
            with open(os.path.join(SRC_DIR, fn), encoding="utf-8") as fh:
                lic = str(json.load(fh).get("license_number") or "")
            if lic:
                existing.add("".join(c for c in lic if c.isdigit()))
        except Exception:
            continue
    minted, skipped_closed, by_boro = 0, 0, {}
    for rec in registry.values():
        fid = "".join(c for c in str(rec.get("facility_id") or "") if c.isdigit())
        ptype = _TYPE_MAP.get((rec.get("program_type") or "").strip())
        if not fid or not ptype or fid in existing:
            continue
        if (rec.get("status") or "") not in ("License", "Registration"):
            skipped_closed += 1
            continue
        prefix, ftype, flabel = ptype
        boro = _BORO_FROM_COUNTY.get((rec.get("county") or "").strip(), "")
        name, addr = rec.get("name") or "", rec.get("address") or ""
        base = f"{prefix}-{_slug(name)}-{_slug(addr)}"
        path = os.path.join(SRC_DIR, base + ".json")
        if os.path.exists(path):
            base = f"{base}-{fid}"
            path = os.path.join(SRC_DIR, base + ".json")
        mix = rec.get("capacity_mix") or {}
        out = {
            "facility_id": base,
            "facility_slug": f"{_slug(name)}-{_slug(boro)}",
            "facility_name": name,
            "license_number": fid,
            "license_status": rec.get("status"),
            "license_expiration": rec.get("license_expiration_date"),
            "address": addr,
            "borough": boro,
            "neighborhood": "",
            "zipcode": rec.get("zip") or "",
            "facility_type": ftype,
            "facility_type_label": flabel,
            "is_open": True,
            "maximum_capacity": rec.get("total_capacity") or "",
            "capacity_infant": mix.get("infant"),
            "capacity_toddler": mix.get("toddler"),
            "capacity_preschool": mix.get("preschool"),
            "capacity_school_age": mix.get("school_age"),
            "source": "NYS OCFS",
            "phone": rec.get("phone") or "",
            "email": "",
            "website": rec.get("profile_url") or "",
            "age_range": "",
            "inspections": [],
            "latitude": float(rec["latitude"]) if rec.get("latitude") else None,
            "longitude": float(rec["longitude"]) if rec.get("longitude") else None,
            "dcid": None,
            "address_private": False,
            "safety": {"score": None, "label": "No Data", "color": "gray"},
        }
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(out, fh, ensure_ascii=False)
        minted += 1
        by_boro[boro] = by_boro.get(boro, 0) + 1
    print(f"Minted {minted} new home-based raw records (by borough: {by_boro}); "
          f"{skipped_closed} closed/inactive registry rows skipped; "
          f"{len(existing)} already had records.")

def main():
    if "--profiles" in sys.argv:
        def _argval(name):
            for i, a in enumerate(sys.argv):
                if a == name and i + 1 < len(sys.argv):
                    return sys.argv[i + 1]
                if a.startswith(name + "="):
                    return a.split("=", 1)[1]
            return None
        lim = _argval("--limit")
        rd = _argval("--refresh-days")
        tb = _argval("--time-budget-min")
        wk = _argval("--workers")
        scrape_profiles(limit=int(lim) if lim else None,
                        refresh_days=int(rd) if rd else None,
                        time_budget_min=float(tb) if tb else None,
                        workers=int(wk) if wk else 1)
        return
    if "--offline" in sys.argv:
        if os.path.exists(OUT):
            data = json.load(open(OUT, encoding="utf-8"))
            print(f"sidecar present: {len(data)} OCFS profiles at {OUT}")
        else:
            print("no sidecar yet; run without --offline (needs network)")
        return

    print("Fetching NYC OCFS registry from data.ny.gov cb42-qumz …")
    data = fetch_all()
    if not data:
        print("No rows fetched (offline or API unreachable). Sidecar unchanged.")
        return
    json.dump(data, open(OUT, "w", encoding="utf-8"), ensure_ascii=False)
    byprog = {}
    for v in data.values():
        byprog[v["program_type"]] = byprog.get(v["program_type"], 0) + 1
    print(f"Wrote {len(data)} NYC OCFS profiles -> {OUT}")
    print(f"By program type: {byprog}")
    mint_missing_homebased(data)
    print("Next: Phase F2 (fetch_ocfs.py --profiles) scrapes violation history per profile.")


if __name__ == "__main__":
    main()
