"""Solicitation Browser: pull DIBBS RFQs, rank them for one vendor.

Run:  python3 app.py     then open http://localhost:8000
Python 3.9+, standard library only.
"""
import collections
import datetime as dt
import json
import pathlib
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import dibbs
import match
import store

ROOT = pathlib.Path(__file__).parent
CLIENT = dibbs.Dibbs()  # one DIBBS session for the whole app: the notice is accepted once and the cookie kept

# Column sorts: key function and whether the first click sorts high-to-low.
SORTS = {
    "score": (lambda r: r["score"], True),
    "sol": (lambda r: r["sol"], False),
    "item": (lambda r: r["item"], False),
    "qty": (lambda r: r["qty"], True),
    "due": (lambda r: r["due"], False),
    "setaside": (lambda r: r["setaside"] != "N", True),
    "posted": (lambda r: r["posted"], True),
}


def pull(days=0):
    """Fetch every day DIBBS holds that we do not (days=0), or only the last N days.

    We ask the site which days exist instead of guessing file names. Days with a posted
    index file come from the file, which is final, so they are never fetched twice.
    Days newer than the newest file (today, as a rule) come from the site's live list.
    """
    results, errors = [], []
    db = store.connect()
    have = store.pulled_days(db)
    try:
        posted = CLIENT.days("recent")
        issued = CLIENT.days("issue")
    except dibbs.DibbsError as e:
        if not have:  # nothing live and nothing held: show the bundled days
            results = load_sample(db)
        return {"ok": False, "error": str(e), "days": results}

    since = dt.date.today() - dt.timedelta(days=days) if days else posted[0]
    plan = [(d, "dibbs") for d in posted if d >= since] + [(d, "live") for d in issued if d > posted[-1]]
    for day, source in sorted(plan, reverse=True):
        key = day.isoformat()
        held = have.get(key)
        if source == "dibbs" and held and held["source"] == "dibbs":
            results.append({"day": key, "rows": held["row_count"], "status": "already held"})
            continue
        try:  # each day stands alone: one bad day must not block the rest
            text = CLIENT.index_file(day) if source == "dibbs" else None
            if text:
                rows = dibbs.parse_index(text, key)
            else:
                rows, source = CLIENT.issued_on(day), "live"
            if rows:
                store.save_day(db, day, rows, source)
            status = "not posted" if not rows else "pulled (live list)" if source == "live" else "pulled"
            results.append({"day": key, "rows": len(rows), "status": status})
        except dibbs.DibbsError as e:
            errors.append(str(e))
            results.append({"day": key, "rows": 0, "status": "failed"})
    # A day with no reply is reported, not fatal. It is not recorded, so the next pull tries it again.
    failed = [r for r in results if r["status"] == "failed"]
    return {"ok": len(failed) < len(results), "error": errors[0] if errors else "", "days": results}


def load_sample(db):
    out = []
    for path in sorted((ROOT / "sample").glob("in*.txt")):
        day = dibbs.day_from_filename(path.name)
        rows = dibbs.parse_index(path.read_text(encoding="latin-1"), day.isoformat())
        store.save_day(db, day, rows, "sample")
        out.append({"day": day.isoformat(), "rows": len(rows), "status": "bundled sample"})
    return out


def api_rfqs(q):
    db = store.connect()
    text = store.get(db, "profile_text")
    small = store.get(db, "small_business") == "1"
    pulls = sorted(store.pulled_days(db).values(), key=lambda p: p["day"])
    profile = match.parse_profile(text)
    today = dt.date.today()
    rows = store.visible_rfqs(db, today.isoformat())
    starred = collections.Counter(r["fsc"] for r in rows if r["status"] == "star")

    for r in rows:
        r["days_left"] = (dt.date.fromisoformat(r["due"]) - today).days
        r["score"], r["reasons"] = match.score(r, profile, small, starred)
        r["url"] = dibbs.rfq_url(r["sol"])
        r["group"] = match.FSG.get(r["fsc"][:2], "") if r["fsc"] else "Part-numbered item"

    live = [r for r in rows if r["days_left"] >= 0 and r["status"] != "dismiss"]
    tabs = {
        "matches": [r for r in live if r["score"] > 0],
        "all": live,
        "star": [r for r in rows if r["status"] == "star"],
        "dismiss": [r for r in rows if r["status"] == "dismiss"],
    }
    tab = q.get("tab", "matches")
    out = tabs.get(tab, tabs["matches"])

    needle = q.get("q", "").strip().upper().replace("-", "")
    if needle:
        out = [r for r in out if needle in r["sol"] or needle in r["nsn"] or needle in r["item"].upper()]
    if q.get("fsg"):
        out = [r for r in out if r["fsc"][:2] == q["fsg"]]
    if q.get("setaside") == "1":
        out = [r for r in out if r["setaside"] != "N"]
    if q.get("due"):
        out = [r for r in out if r["days_left"] <= int(q["due"])]
    # Sort the whole view before cutting it to a page, so "top N" is true for any column.
    key, high_first = SORTS.get(q.get("sort"), SORTS["score"])
    desc = q["dir"] == "desc" if q.get("dir") in ("asc", "desc") else high_first
    out.sort(key=lambda r: (r["due"], r["sol"]))  # ties: soonest due first
    out.sort(key=key, reverse=desc)
    limit = max(1, min(3000, int(q.get("limit") or 300)))

    # Busiest classes among open RFQs. Each is labelled with its most common item name,
    # so a vendor with an empty profile can still pick classes by recognising parts.
    by_fsc = collections.defaultdict(collections.Counter)
    for r in live:
        if r["fsc"]:
            by_fsc[r["fsc"]][r["item"].split(",")[0]] += 1
    classes = sorted(by_fsc.items(), key=lambda kv: -sum(kv[1].values()))[:14]
    groups = collections.Counter(r["fsc"][:2] for r in live if r["fsc"])

    return {
        "rows": out[:limit],
        "total": len(out),
        "counts": {k: len(v) for k, v in tabs.items()},
        "profile": profile,
        "profile_text": text,
        "small_business": small,
        "classes": [
            {"fsc": f, "count": sum(c.values()), "example": ", ".join(n for n, _ in c.most_common(2)).title(),
             "group": match.FSG.get(f[:2], "")}
            for f, c in classes
        ],
        "groups": [{"code": g, "name": match.FSG.get(g, "Group " + g), "count": n} for g, n in sorted(groups.items())],
        "pulls": pulls,
    }


class Handler(BaseHTTPRequestHandler):
    def send_json(self, data, code=200):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/":
            body = (ROOT / "static" / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif url.path.startswith("/pdf/"):
            # DIBBS marks its consent cookie SameSite=Strict, so a browser never sends it on a
            # click from another site and the notice shows every time. The server already holds
            # an accepted session, so it fetches the document and hands it over.
            sol = url.path[5:].upper()
            try:
                if not (len(sol) == 13 and sol.isalnum()):
                    raise dibbs.NotFound(sol)
                body = CLIENT.pdf(sol)
            except dibbs.DibbsError as e:
                return self.send_json({"error": "No PDF from DIBBS for %s (%s)" % (sol, e)}, 502)
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Disposition", 'inline; filename="%s.pdf"' % sol)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif url.path == "/api/rfqs":
            self.send_json(api_rfqs({k: v[0] for k, v in parse_qs(url.query).items()}))
        else:
            self.send_json({"error": "not found"}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        data = json.loads(self.rfile.read(length) or b"{}")
        path = urlparse(self.path).path
        if path == "/api/profile":
            db = store.connect()
            store.put(db, "profile_text", data.get("text", ""))
            store.put(db, "small_business", "1" if data.get("small_business") else "0")
            self.send_json({"ok": True})
        elif path == "/api/triage":
            if data.get("status") not in ("", "star", "dismiss"):
                return self.send_json({"error": "bad status"}, 400)
            store.set_status(store.connect(), int(data["id"]), data["status"])
            self.send_json({"ok": True})
        elif path == "/api/pull":
            self.send_json(pull(max(0, min(60, int(data.get("days") or 0)))))
        else:
            self.send_json({"error": "not found"}, 404)

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    if not store.pulled_days(store.connect()):
        print("First run: pulling every day DIBBS holds, about 30 (two minutes)...", flush=True)
        result = pull()
        for d in result["days"]:
            print("  %(day)s  %(rows)5d  %(status)s" % d)
        if not result["ok"]:
            print("  DIBBS pull failed: %s" % result["error"])
    print("Solicitation Browser on http://localhost:%d" % port)
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
