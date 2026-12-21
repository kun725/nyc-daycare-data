#!/usr/bin/env python3
"""Watch when the state changes a violation's status on a visit it already posted.

2026-12-21: the state posts a visit with a status word on every cited item
("Not Corrected", "Corrected", "Corrected on-Site") and later edits that word
in place. Nothing public says when. We need to know, because it decides how
often an old visit has to be read again: on the next visit's upload, on a
fixed cadence, or on the day the correction is accepted.

So a small panel of providers whose NEWEST visit holds an uncorrected item is
read on every capture run (three a day), and every change is written down with
the time we saw it and whether a new visit appeared on the provider's history
page in the same read. A visit stays on the panel for KEEP_DAYS after its last
item clears, so a status that goes back from corrected to uncorrected would be
seen too.

State lives in data/processed/status_tracker.json:
  visits: {"<fid>|<visit id>": {fid, visit_id, date, added, items{code: status},
           page_ids[...], last_checked, checks, cleared_at?, retired?}}
  events: [{at, kind: "status"|"new_visit", ...}]

A read that fails or yields no itemized block changes nothing and logs nothing:
a gap in our reading must never look like a change at the state.
"""
import datetime as _dt
import json
import os
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fetch_ocfs as fo  # noqa: E402

TRACK = os.path.normpath(os.path.join(HERE, "..", "data", "processed", "status_tracker.json"))
PANEL_SIZE = 25      # open visits watched at once; 2-3 requests each per run
RECENT_DAYS = 60     # a visit joins only if it is this recent and still holds an open item
KEEP_DAYS = 90       # keep reading this long after the last item cleared (reversal watch)


def _now_iso():
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def load(path=None):
    path = path or TRACK
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return {"visits": {}, "events": []}


def save(state, path=None):
    path = path or TRACK
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False, indent=1, sort_keys=True)


def _active(state):
    return {k: v for k, v in state["visits"].items() if not v.get("retired")}


def pick_entrants(cache, state, today):
    """Fill the panel: providers whose newest visit is recent and holds an
    uncorrected item. Newest visits first, so the panel watches a status from
    as close to its posting as we can get."""
    # Slots count visits that still hold an open item; a cleared visit kept for
    # the reversal watch does not block a new one from joining.
    room = PANEL_SIZE - sum(1 for v in _active(state).values()
                            if any(s in fo.OPEN_WORDS for s in v["items"].values()))
    if room <= 0:
        return []
    floor = (today - _dt.timedelta(days=RECENT_DAYS)).isoformat()
    tracked_fids = {v["fid"] for v in _active(state).values()}
    cands = []
    for fid, e in cache.items():
        insps = [i for i in (e.get("inspections") or []) if i.get("id") and i.get("date")]
        if not insps or fid in tracked_fids:
            continue
        newest = max(insps, key=lambda i: i["date"])
        if newest["date"] >= floor and fo._open_items(newest):
            cands.append((newest["date"], fid, newest))
    cands.sort(key=lambda c: (c[0], c[1]), reverse=True)
    out = []
    for date, fid, insp in cands[:room]:
        key = f"{fid}|{insp['id']}"
        if key in state["visits"]:
            continue
        state["visits"][key] = {
            "fid": fid, "visit_id": insp["id"], "date": date,
            "added": today.isoformat(),
            "items": {v["code"]: v.get("status") for v in insp.get("violations") or []},
            "page_ids": None, "last_checked": None, "checks": 0}
        out.append(key)
    return out


def read_visit(fid, visit_id, visit_date, today, get, delay):
    """-> (items {code: status} or None, visits on the provider's current page
    [{id, date}] or None). None means the read told us nothing."""
    page = get(fo.HIST_TMPL.format(fid))
    time.sleep(delay)
    visits = fo._parse_history_v2(page)
    if not visits and fo.NO_HISTORY_MARK not in page.lower():
        return None, None                       # the state's error page
    listed = [{"id": v["id"], "date": v["date"]} for v in visits if v["id"]]
    hit = next((v for v in visits if v["id"] == visit_id), None)
    if hit is None and visit_date[:4] != str(today.year):
        # Earlier years sit on their own page.
        ypage = get(fo.YEAR_TMPL.format(fid, visit_date[:4]))
        time.sleep(delay)
        hit = next((v for v in fo._parse_history_v2(ypage) if v["id"] == visit_id), None)
    if hit is None or not hit.get("chk_id"):
        return None, listed
    chk = get(fo.CHK_TMPL.format(hit["chk_id"], fid))
    time.sleep(delay)
    blocks = fo._parse_violation_blocks(fo._checklist_segment(chk, visit_id))
    if not blocks:
        return None, listed
    return ({code: ("Corrected on-Site" if onsite else (word or "Not Corrected"))
             for code, _desc, word, onsite in blocks}, listed)


def diff_items(old, new):
    """[(code, from, to, reversal)] for every item whose status word differs.
    A reversal is an item the state had as settled that it now calls open."""
    out = []
    for code in sorted(set(old) | set(new)):
        a, b = old.get(code), new.get(code)
        if a != b:
            out.append((code, a, b,
                        bool(a is not None and a not in fo.OPEN_WORDS and b in fo.OPEN_WORDS)))
    return out


def step(state, cache, today, now_iso, get=None, delay=2.0):
    """One pass over the panel. Returns counts for the run log."""
    get = get or fo._get_page
    counts = {"added": len(pick_entrants(cache, state, today)),
              "read": 0, "failed": 0, "changes": 0, "new_visits": 0, "retired": 0}
    for key, rec in sorted(_active(state).items()):
        try:
            items, listed = read_visit(rec["fid"], rec["visit_id"], rec["date"], today, get, delay)
        except Exception:
            items, listed = None, None
        fresh = []
        if listed is not None:
            if rec.get("page_ids") is not None:
                fresh = [v for v in listed if v["id"] not in rec["page_ids"]]
                for v in fresh:
                    state["events"].append({
                        "at": now_iso, "kind": "new_visit", "fid": rec["fid"],
                        "tracked_visit": rec["visit_id"], "new_visit": v["id"],
                        "new_visit_date": v["date"], "prev_check": rec.get("last_checked")})
                counts["new_visits"] += len(fresh)
            rec["page_ids"] = sorted(set(rec.get("page_ids") or []) | {v["id"] for v in listed})
        if items is None:
            counts["failed"] += 1
            continue
        counts["read"] += 1
        days = (today - _dt.date.fromisoformat(rec["date"])).days
        for code, a, b, reversal in diff_items(rec["items"], items):
            state["events"].append({
                "at": now_iso, "kind": "status", "fid": rec["fid"],
                "visit_id": rec["visit_id"], "visit_date": rec["date"], "code": code,
                "from": a, "to": b, "days_since_visit": days, "reversal": reversal,
                "new_visit_same_check": [v["id"] for v in fresh],
                # First read after joining compares against what our crawl held,
                # which may be days old: the change is real, its timing is not.
                "baseline": rec["checks"] == 0,
                "prev_check": rec.get("last_checked")})
            counts["changes"] += 1
        rec["items"] = items
        rec["last_checked"] = now_iso
        rec["checks"] += 1
        if any(s in fo.OPEN_WORDS for s in items.values()):
            rec.pop("cleared_at", None)
        else:
            rec.setdefault("cleared_at", today.isoformat())
            if (today - _dt.date.fromisoformat(rec["cleared_at"])).days > KEEP_DAYS:
                rec["retired"] = today.isoformat()
                counts["retired"] += 1
    return counts


def summary(state):
    ev = [e for e in state["events"] if e["kind"] == "status" and not e.get("baseline")]
    cleared = [e for e in ev if e["from"] in fo.OPEN_WORDS and e["to"] not in fo.OPEN_WORDS
               and e["to"] is not None]
    with_visit = [e for e in cleared if e.get("new_visit_same_check")]
    days = [e["days_since_visit"] for e in cleared]
    med = f"{statistics.median(days):g}" if days else "n/a"
    return (f"status tracker: {len(_active(state))} visits watched; "
            f"{len(cleared)} items seen to clear (timed), {len(with_visit)} of them in the "
            f"same read a new visit appeared; median {med} days after the visit; "
            f"{sum(1 for e in ev if e.get('reversal'))} went back to uncorrected; "
            f"{sum(1 for e in state['events'] if e['kind'] == 'new_visit')} new visits seen.")


def main():
    cache = {}
    if os.path.exists(fo.PROFILE_CACHE):
        with open(fo.PROFILE_CACHE, encoding="utf-8") as fh:
            cache = json.load(fh)
    state = load()
    c = step(state, cache, fo._today(), _now_iso())
    save(state)
    print(f"status tracker run: {c['added']} joined, {c['read']} read, {c['failed']} not readable, "
          f"{c['changes']} status changes, {c['new_visits']} new visits, {c['retired']} retired.")
    print(summary(state))


if __name__ == "__main__":
    main()
