#!/usr/bin/env python3
"""Does what we hold for a home-based provider match the state's page today?

2026-12-21: every check we had asked "did we capture each visit". None asked
"does what we captured still match the source". For months it did not: status
words frozen at first read, cited visits with no item list. A person comparing
one page by hand found it.

So once a day a random sample of listed providers is read from the state and
compared with our copy, field by field, for the current year's visits:
  - a visit the state lists that we do not hold        (visit_missing_here)
  - a visit we hold that the state does not list       (visit_not_at_state)
  - "violations found" yes/no differs                  (result_differs)
  - the cited items differ                             (items_differ)
  - an item's status word differs                      (status_differs)
  - both sides say fixed, in different words           (wording_differs)
The number that matters is how many sampled providers differ on the record.
"Corrected" here against "Corrected on-Site" at the state changes nothing a
parent reads as open or fixed, so a provider whose only differences are of
that kind is counted apart ("wording_only") and a non-zero "differ" always
means a real fault. The separate count stays: it is the tally of changes the
state made to items we treated as settled.

Our copy of a provider is up to 14 days old by design, so some difference is
expected lag; each result carries the age of our copy so lag can be told from
a fault. A page that cannot be read is counted as unreadable, never as a
match or a difference.

Also counted, with no request at all: providers where we show an uncorrected
item on a visit that a LATER visit with no violations follows. That is not
proof (the state's checklist is partial) but it is the contradiction that was
sitting in our own data on 2026-12-21.

State: data/processed/match_check.json, the last KEEP_DAYS days. Runs once per
calendar day (the first capture run of the day), about 3 requests per provider
at the crawl's own pace.
"""
import datetime as _dt
import json
import os
import random
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fetch_ocfs as fo  # noqa: E402

OUT = os.path.normpath(os.path.join(HERE, "..", "data", "processed", "match_check.json"))
SAMPLE = 30         # providers a day: about 90 requests, 2% of a normal day's crawl
MAX_CITED = 3       # newest cited visits whose items are compared, per provider
KEEP_DAYS = 60
FIXED_WORDS = ("Corrected", "Corrected on-Site")   # both mean the item is fixed
WORDING = "wording_differs"


def load(path=None):
    path = path or OUT
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return {"days": {}}


def save(state, path=None):
    with open(path or OUT, "w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False, indent=1, sort_keys=True)


def listed_fids(registry):
    """The providers that have a page: the same filter the crawl uses."""
    out = []
    for rec in registry.values():
        fid = "".join(c for c in str(rec.get("facility_id") or "") if c.isdigit())
        if fid and rec.get("program_type") in ("FDC", "GFDC"):
            out.append(fid)
    return sorted(set(out))


def pick(fids, cache, today, n=SAMPLE):
    """A different random sample each day, the same one if the day is re-run.
    Only providers we hold a crawl for: one never crawled has nothing to compare."""
    pool = [f for f in fids if (cache.get(f) or {}).get("fetched_at")]
    return sorted(random.Random(today.isoformat()).sample(pool, min(n, len(pool))))


def _pairs(items):
    return sorted((c, s) for c, s in items)


def compare(fid, entry, today, get, delay):
    """-> {"fid", "age_days", "visits", "diffs": [...]} or None if unreadable."""
    page = get(fo.HIST_TMPL.format(fid))
    time.sleep(delay)
    visits = fo._parse_history_v2(page)
    if not visits and fo.NO_HISTORY_MARK not in page.lower():
        return None                                  # the state's error page
    year = str(today.year)
    listed = {v["id"]: v for v in visits if v["id"] and v["date"].startswith(year)}
    held = {i["id"]: i for i in (entry.get("inspections") or [])
            if i.get("id") and (i.get("date") or "").startswith(year)}
    # Complaint inspections are listed on the state's Complaint History page,
    # not on the history page (2026-12-24: every one we held was reported here
    # as "not at the state", and one we did not hold was never noticed).
    cmp_rows, cmp_dates = [], set()
    try:
        cpage = get(fo.CMP_TMPL.format(fid))
        time.sleep(delay)
        cmp_rows = [r for r in fo._parse_complaint_visits(cpage) if r["date"].startswith(year)]
        cmp_dates = fo._complaint_dates(cpage)
    except Exception:
        pass
    ours = [i for i in (entry.get("inspections") or [])
            if (i.get("date") or "").startswith(year)]

    def _held_for(row):
        return next((i for i in ours if i.get("chk_id") == row["chk_id"]), None) or next(
            (i for i in ours if fo._is_complaint(i) and i.get("date") == row["date"]), None)

    cmp_held = [(r, _held_for(r)) for r in cmp_rows]
    on_cmp_page = {id(i) for _r, i in cmp_held if i is not None}
    diffs = []
    for vid in sorted(set(listed) - set(held)):
        diffs.append({"kind": "visit_missing_here", "visit": vid, "date": listed[vid]["date"]})
    for r, i in cmp_held:
        if i is None:
            diffs.append({"kind": "visit_missing_here", "visit": f"complaint {r['date']}",
                          "date": r["date"]})
    for vid in sorted(set(held) - set(listed)):
        if id(held[vid]) in on_cmp_page or (
                fo._is_complaint(held[vid]) and held[vid].get("date") in cmp_dates):
            continue
        diffs.append({"kind": "visit_not_at_state", "visit": vid, "date": held[vid].get("date")})
    both = sorted(set(listed) & set(held), key=lambda k: listed[k]["date"], reverse=True)
    for vid in both:
        if bool(held[vid].get("had_violation")) != bool(listed[vid]["found"]):
            diffs.append({"kind": "result_differs", "visit": vid, "date": listed[vid]["date"],
                          "ours": bool(held[vid].get("had_violation")),
                          "state": bool(listed[vid]["found"])})
    cited = [(vid, listed[vid]["chk_id"], listed[vid]["date"], held[vid])
             for vid in both if listed[vid]["found"] and listed[vid].get("chk_id")]
    cited += [(i.get("id") or f"complaint {r['date']}", r["chk_id"], r["date"], i)
              for r, i in cmp_held if i is not None and r["found"]]
    for vid, chk_id, vdate, ours_row in cited[:MAX_CITED]:
        chk = get(fo.CHK_TMPL.format(chk_id, fid))
        time.sleep(delay)
        blocks = fo._parse_violation_blocks(
            fo._checklist_segment(chk, ours_row.get("id") or "", vdate))
        state_items = [(c, "Corrected on-Site" if onsite else (word or "Not Corrected"))
                       for c, _d, word, onsite in blocks]
        our_items = [(v.get("code"), v.get("status")) for v in ours_row.get("violations") or []]
        if not state_items and not our_items:
            continue                                 # not itemized on either side
        if sorted(c for c, _ in state_items) != sorted(c for c, _ in our_items):
            diffs.append({"kind": "items_differ", "visit": vid, "date": vdate,
                          "ours": len(our_items), "state": len(state_items)})
        elif _pairs(state_items) != _pairs(our_items):
            ours, theirs = dict(_pairs(our_items)), dict(_pairs(state_items))
            for code in sorted(theirs):
                if ours.get(code) != theirs[code]:
                    both_fixed = ours.get(code) in FIXED_WORDS and theirs[code] in FIXED_WORDS
                    diffs.append({"kind": WORDING if both_fixed else "status_differs",
                                  "visit": vid,
                                  "date": vdate, "code": code,
                                  "ours": ours.get(code), "state": theirs[code]})
    age = None
    if entry.get("fetched_at"):
        age = (today - _dt.date.fromisoformat(entry["fetched_at"][:10])).days
    return {"fid": fid, "age_days": age, "visits": len(both), "diffs": diffs}


def open_under_later_clean(cache, fids):
    """Providers showing an uncorrected item on a visit that a later visit
    with no violations follows. Counted from our own copy, no request."""
    n = 0
    for f in fids:
        insps = [i for i in ((cache.get(f) or {}).get("inspections") or []) if i.get("date")]
        clean = [i["date"] for i in insps if not i.get("had_violation")]
        if not clean:
            continue
        last_clean = max(clean)
        if any(fo._open_items(i) and i["date"] < last_clean for i in insps):
            n += 1
    return n


def run_day(state, cache, fids, today, get=None, delay=2.0):
    """One day's check. Returns the day's record, or None if already done."""
    key = today.isoformat()
    if key in state["days"]:
        return None
    get = get or fo._get_page
    results, unreadable = [], 0
    sample = pick(fids, cache, today)
    for fid in sample:
        try:
            r = compare(fid, cache[fid], today, get, delay)
        except Exception:
            r = None
        if r is None:
            unreadable += 1
        else:
            results.append(r)
    differ = [r for r in results if any(d["kind"] != WORDING for d in r["diffs"])]
    wording = [r for r in results if r["diffs"] and all(d["kind"] == WORDING for d in r["diffs"])]
    kinds = {}
    for r in differ + wording:
        for d in r["diffs"]:
            kinds[d["kind"]] = kinds.get(d["kind"], 0) + 1
    day = {"sampled": len(sample), "readable": len(results), "unreadable": unreadable,
           "match": len(results) - len(differ) - len(wording), "differ": len(differ),
           "wording_only": len(wording), "wording_only_list": wording, "kinds": kinds,
           "open_under_later_clean": open_under_later_clean(cache, fids),
           "listed": len(fids), "differing": differ}
    state["days"][key] = day
    floor = (today - _dt.timedelta(days=KEEP_DAYS)).isoformat()
    for k in [k for k in state["days"] if k < floor]:
        del state["days"][k]
    return day


def line(key, day):
    kinds = ", ".join(f"{n} {k}" for k, n in sorted(day["kinds"].items())) or "none"
    return (f"match check {key}: {day['sampled']} providers sampled, {day['readable']} readable, "
            f"{day['match']} match the state, {day['differ']} differ ({kinds}), "
            f"{day.get('wording_only', 0)} differ only in the wording of a fixed item; "
            f"{day['open_under_later_clean']} of {day['listed']} listed providers show an "
            f"uncorrected item under a later clean inspection.")


def main():
    cache, registry = {}, {}
    if os.path.exists(fo.PROFILE_CACHE):
        with open(fo.PROFILE_CACHE, encoding="utf-8") as fh:
            cache = json.load(fh)
    if os.path.exists(fo.OUT):
        with open(fo.OUT, encoding="utf-8") as fh:
            registry = json.load(fh)
    state, today = load(), fo._today()
    day = run_day(state, cache, listed_fids(registry), today)
    if day is None:
        print(f"match check {today.isoformat()}: already run today.")
        print(line(today.isoformat(), state["days"][today.isoformat()]))
        return
    save(state)
    print(line(today.isoformat(), day))
    for r in day["differing"][:10]:
        print(f"  {r['fid']} (our copy {r['age_days']}d old): "
              + "; ".join(f"{d['kind']} {d.get('date')}" for d in r["diffs"][:4]))
    for r in day["wording_only_list"][:10]:
        print(f"  {r['fid']} (our copy {r['age_days']}d old): wording only, "
              + "; ".join(f"{d.get('code')} {d.get('date')}" for d in r["diffs"][:4]))
    if day["readable"] >= 10 and day["differ"] > 0.5 * day["readable"]:
        print(f"::warning title=Home-based copy differs from the state::{day['differ']} of "
              f"{day['readable']} sampled providers differ from the state's page.")


if __name__ == "__main__":
    main()
