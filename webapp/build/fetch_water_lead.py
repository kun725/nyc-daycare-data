#!/usr/bin/env python3
"""
NYC Daycare Check — Article 47 water-lead test status, per center.

Scrapes the DOHMH Child Care Connect DETAIL page for two safety fields that
exist in NO open-data export:
    water_lead_test_done  — the center has had drinking water tested for lead
                            (NYC Article 47 requires a test every 3 years)
    water_lead_elevated   — any sample exceeded the 15 ppb action threshold

ROUTE (changed by the city around 2026-11-04). The page used to answer a plain
    GET  /ChildCare/detail.action?linkPK={dcid}
It now answers that GET with HTTP 200 and an EMPTY SHELL: the "Drinking Water
Testing" heading, no program, no result. The real page is reached the way the
city's own search results reach it:
    POST /ChildCare/search   searchBean.linkPK={dcid}  searchBean.redirect=wdetail
which redirects to detail.action carrying a session.

THE RULE THIS FILE EXISTS TO KEEP (2026-12-01). The old parser returned
(None, None) for a page without the label, and main() wrote that over the
stored result with a fresh timestamp. When the route changed, every run
"succeeded": 2,382 results were replaced by blanks in two days, the vintage
gate saw fresh stamps, and a published monthly brief said elevated results had
fallen from 80 to 0. So:

  * A page is READ only when it carries the label "Water Lead Test Done"
    followed by Yes or No.
  * A real program page with no water result on it is NO_RESULT. The city
    publishes none for school-based programs (measured 2026-12-01: 6 of 6
    sampled). It stamps a record that holds no result so it is not asked
    again for 30 days, and it NEVER replaces a result we hold.
  * Anything else is UNREADABLE (the empty shell). It never touches the
    stored result or its timestamp. It is counted.
  * More than half unreadable (after 25) aborts with exit 3, unless the
    portal still answers for a program whose result we already hold
    (portal_answers). Then the pages are the problem, not the portal, and
    the run goes on.
  * A run that finishes notes, on each record that was unreadable, the time
    it was asked (water_lead_unreadable_at). That record waits
    RETRY_UNREADABLE_DAYS and goes to the back of the queue. An aborted run
    notes nothing, so an outage cannot push anything back. Why: on 2026-12-01
    the first run read 743 pages and found 41 that never load. Those 41 sorted
    to the front of every later run, the abort fired on them, and 6 runs in
    a row read nothing while 2,000 readable pages waited behind them.
  * A record holding a stamp but no result is due again after RETRY_BLANK_DAYS,
    so the blanks written in November refill themselves.

Self-limiting: only records whose water_lead_updated stamp is older than
REFRESH_AFTER_DAYS are re-scraped. The underlying data changes on a 3-year
legal cycle — 30 days is comfortably fresh.

Usage:
    python webapp/build/fetch_water_lead.py            # due records only
    python webapp/build/fetch_water_lead.py --force    # everything with a dcid
    python webapp/build/fetch_water_lead.py --limit 50 # smoke test
"""
import argparse
import datetime as dt
import glob
import http.cookiejar
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
FAC_DIR = os.path.normpath(os.path.join(HERE, "..", "data", "processed", "facilities"))
SEARCH = "https://a816-healthpsi.nyc.gov/ChildCare/search"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; NYCDaycareCheck/1.0; +https://nycdaycarecheck.com)",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
REQUEST_DELAY = 0.4
REQUEST_TIMEOUT = 30
REFRESH_AFTER_DAYS = 30
RETRY_BLANK_DAYS = 3
RETRY_UNREADABLE_DAYS = 7
MAX_FAIL_RATIO = 0.5   # abort if more than half of attempts fail or are unreadable
RECHECK_AFTER = 26     # bad pages between two checks that the portal still answers
CONTROLS = 3           # programs with a held result asked in each such check

LABEL_DONE = "Water Lead Test Done"
LABEL_ELEVATED = "Water Lead Test Elevated"

# fetch_one() outcomes
READ = "read"              # the label and a Yes/No were on the page
NO_RESULT = "no_result"    # a real program page, and the city shows no water result
UNREADABLE = "unreadable"  # HTTP 200 but no result on it (the empty shell)
ERROR = "error"            # transport failure


class _TextParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.chunks = []

    def handle_data(self, data):
        s = data.strip()
        if s:
            self.chunks.append(s)

    def handle_comment(self, data):
        # The empty shell keeps its old table inside an HTML comment. Comments
        # are not page content and must never be parsed as one.
        return


def parse_water(html):
    """(test_done, elevated, readable) from the detail-page text.

    readable is True only when the page states, in the city's own words,
    whether a water lead test was done. Without that sentence there is no
    answer on the page, and (None, None, False) says so instead of looking
    like "not tested".
    """
    p = _TextParser()
    p.feed(html)
    words = " ".join(p.chunks).split()
    text = " ".join(words)

    def find_yn(label, stop):
        i = text.find(label)
        if i == -1:
            return None
        rest = text[i + len(label):]
        j = rest.find(stop) if stop else -1
        if j != -1:
            rest = rest[:j]
        first = rest.strip().split(" ", 1)[0].strip(":.,").lower() if rest.strip() else ""
        if first == "yes":
            return True
        if first == "no":
            return False
        return None

    done = find_yn(LABEL_DONE, LABEL_ELEVATED)
    elevated = find_yn(LABEL_ELEVATED, "Performance History")
    if done is None:
        return None, None, False
    return done, elevated, True


def is_program_page(html):
    """True when the page is a real program's page (it names a permit and a
    contact block), whether or not it carries a water result. The empty shell
    has neither."""
    p = _TextParser()
    p.feed(html)
    text = " ".join(" ".join(p.chunks).split())
    return "Contact Information" in text and "Permit Number" in text


def _opener():
    jar = http.cookiejar.CookieJar()
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))


def fetch_one(dcid, opener=None):
    """(done, elevated, outcome) — outcome is READ, NO_RESULT, UNREADABLE or ERROR."""
    body = urllib.parse.urlencode({
        "searchBean.linkPK": dcid,
        "searchBean.redirect": "wdetail",
        "searchBean.pageroffset": "0",
    }).encode()
    for attempt in range(3):
        try:
            op = opener or _opener()
            req = urllib.request.Request(SEARCH, data=body, headers=HEADERS)
            with op.open(req, timeout=REQUEST_TIMEOUT) as r:
                html = r.read().decode("utf-8", "replace")
            done, elev, readable = parse_water(html)
            if readable:
                return done, elev, READ
            return None, None, (NO_RESULT if is_program_page(html) else UNREADABLE)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(30)
                continue
            if e.code >= 500:
                time.sleep(5)
                continue
            return None, None, ERROR
        except Exception:
            if attempt < 2:
                time.sleep(2)
                continue
            return None, None, ERROR
    return None, None, ERROR


def portal_answers(control_dcids, fetch, sleep=time.sleep):
    """True when the portal gives a readable result for a program we already
    hold one for. Asked only when a run is about to abort."""
    for dcid in control_dcids[:CONTROLS]:
        _done, _elev, outcome = fetch(dcid)
        sleep(REQUEST_DELAY)
        if outcome == READ:
            return True
    return False


def is_due(d, force, cutoff_iso, blank_cutoff_iso, unreadable_cutoff_iso=""):
    """Should this record be scraped now?"""
    if force:
        return True
    if (d.get("water_lead_unreadable_at") or "") > unreadable_cutoff_iso:
        return False        # its page did not load a few days ago; wait
    stamp = d.get("water_lead_updated") or ""
    if not stamp or stamp < cutoff_iso:
        return True
    # Stamped, holding no result, and never confirmed as "the city shows
    # none": the November blanks. Ask again after a few days instead of
    # waiting out the full window on an answer we never got.
    return (d.get("water_lead_test_done") is None
            and not d.get("water_lead_no_result")
            and stamp < blank_cutoff_iso)


def apply_result(d, done, elev, outcome, now_iso):
    """Write a READ result into the record. Returns True when d changed.

    The single place a stored result is replaced. UNREADABLE and ERROR leave
    the record exactly as it was, timestamp included. NO_RESULT stamps a
    record that holds nothing and leaves one that holds a result alone.
    """
    if outcome == READ:
        d["water_lead_test_done"] = done
        d["water_lead_elevated"] = elev
        d["water_lead_updated"] = now_iso
        d.pop("water_lead_no_result", None)
        d.pop("water_lead_unreadable_at", None)
        return True
    if outcome == NO_RESULT and d.get("water_lead_test_done") is None:
        d["water_lead_elevated"] = None
        d["water_lead_updated"] = now_iso
        d["water_lead_no_result"] = True
        d.pop("water_lead_unreadable_at", None)
        return True
    return False


def main(argv=None, fetch=fetch_one, sleep=time.sleep):
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="re-scrape everything with a dcid")
    ap.add_argument("--limit", type=int, default=0, help="cap targets (smoke test)")
    ap.add_argument("--days", type=int, default=REFRESH_AFTER_DAYS)
    args = ap.parse_args(argv)

    now_dt = dt.datetime.now(dt.timezone.utc)
    cutoff = (now_dt - dt.timedelta(days=args.days)).isoformat()
    blank_cutoff = (now_dt - dt.timedelta(days=RETRY_BLANK_DAYS)).isoformat()
    unreadable_cutoff = (now_dt - dt.timedelta(days=RETRY_UNREADABLE_DAYS)).isoformat()
    targets, held, controls = [], 0, []
    for p in sorted(glob.glob(os.path.join(FAC_DIR, "*.json"))):
        if os.path.basename(p).startswith("_"):
            continue
        try:
            d = json.load(open(p, encoding="utf-8"))
        except Exception:
            continue
        if d.get("source") != "DOHMH" or not d.get("dcid"):
            continue
        if d.get("water_lead_test_done") is not None:
            held += 1
            controls.append((d.get("water_lead_updated") or "", d["dcid"]))
        if is_due(d, args.force, cutoff, blank_cutoff, unreadable_cutoff):
            targets.append((p, d))
    # Records with no result first: they are what a parent sees as a gap.
    # A page that did not load last time goes behind every page not yet asked.
    targets.sort(key=lambda t: (bool(t[1].get("water_lead_unreadable_at")),
                                t[1].get("water_lead_test_done") is not None))
    due = len(targets)
    if args.limit:
        targets = targets[: args.limit]

    est = len(targets) * (REQUEST_DELAY + 0.4) / 60
    print(f"[water_lead] {held} centers hold a result; {due} due, taking {len(targets)} "
          f"(window {args.days}d, ~{est:.0f} min)")
    if not targets:
        print("[water_lead] all fresh — nothing to do")
        return 0

    now = now_dt.isoformat()
    updated = errors = unreadable = elevated = tested = no_result = kept = 0
    did_not_load = []
    # Newest results first: the pages most likely to still read today.
    controls = [dcid for _stamp, dcid in sorted(controls, reverse=True)]
    next_check = RECHECK_AFTER
    for i, (p, d) in enumerate(targets, 1):
        done, elev, outcome = fetch(d["dcid"])
        if outcome == ERROR:
            errors += 1
        elif outcome == UNREADABLE:
            unreadable += 1
            did_not_load.append((p, d))
        elif apply_result(d, done, elev, outcome, now):
            json.dump(d, open(p, "w", encoding="utf-8"), ensure_ascii=False)
            if outcome == NO_RESULT:
                no_result += 1
            else:
                updated += 1
                if done:
                    tested += 1
                if elev:
                    elevated += 1
        else:
            kept += 1      # the city's page shows no result now; ours is kept
        bad = errors + unreadable
        if bad >= next_check and bad / i > MAX_FAIL_RATIO and portal_answers(controls, fetch, sleep):
            print(f"[water_lead] {bad}/{i} pages gave no result, but the portal answers "
                  "for a program we hold a result for; going on")
            next_check = bad + RECHECK_AFTER
        elif bad >= next_check and bad / i > MAX_FAIL_RATIO:
            print(f"[water_lead] ABORT: {bad}/{i} pages gave no result "
                  f"({unreadable} unreadable, {errors} errors) — the portal is down or "
                  "its page changed; stored results left untouched")
            return 3
        if i % 100 == 0 or i == len(targets):
            print(f"  [{i:,}/{len(targets):,}] updated={updated} tested={tested} "
                  f"elevated={elevated} no_result={no_result} kept={kept} "
                  f"unreadable={unreadable} errors={errors}")
        sleep(REQUEST_DELAY)

    # Only a run that finished gets here (an abort returned above).
    for p, d in did_not_load:
        d["water_lead_unreadable_at"] = now
        json.dump(d, open(p, "w", encoding="utf-8"), ensure_ascii=False)

    print(f"[water_lead] done — {updated} updated, {tested} tested, "
          f"{elevated} elevated, {no_result} with no result published, "
          f"{kept} held results kept where the page now shows none, "
          f"{unreadable} unreadable (result untouched, asked again in "
          f"{RETRY_UNREADABLE_DAYS} days), {errors} errors")
    return 0


if __name__ == "__main__":
    sys.exit(main())
