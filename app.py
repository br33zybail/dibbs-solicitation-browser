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
PAGE_LIMIT = 300


def pull(days=14):
    """Fetch the posting days we do not hold yet.

    Past days come from the daily index file, which is final once posted, so a day held
    from a file is never fetched again. The file for a day appears the day after, so
    today (and yesterday, until its file is up) is read from the site's live list.
    """
    results, errors = [], []
    db = store.connect()
    have = store.pulled_days(db)
    client = dibbs.Dibbs()
    today = dt.date.today()
    for back in range(days):
        day = today - dt.timedelta(days=back)
        key = day.isoformat()
        held = have.get(key)
        if held and held["source"] == "dibbs":
            results.append({"day": key, "rows": held["row_count"], "status": "already held"})
            continue
        try:  # each day stands alone: one bad day must not block the rest
            text = None if back == 0 else client.index_file(day)
            if text is not None:
                rows, source = dibbs.parse_index(text, key), "dibbs"
            elif back <= 1:
                rows, source = client.issued_on(day), "live"
            else:
                rows, source = [], ""
            if rows:
                store.save_day(db, day, rows, source)
            status = "not posted" if not rows else "pulled (live list)" if source == "live" else "pulled"
            results.append({"day": key, "rows": len(rows), "status": status})
        except dibbs.DibbsError as e:
            errors.append(str(e))
            results.append({"day": key, "rows": 0, "status": "failed"})
    if not store.pulled_days(db):  # nothing live and nothing held: show the bundled days
        results += load_sample(db)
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
    rows = store.all_rfqs(db)
    pulls = sorted(store.pulled_days(db).values(), key=lambda p: p["day"])
    profile = match.parse_profile(text)
    today = dt.date.today()
    starred = collections.Counter(r["fsc"] for r in rows if r["status"] == "star")

    for r in rows:
        r["days_left"] = (dt.date.fromisoformat(r["due"]) - today).days
        r["score"], r["reasons"] = match.score(r, profile, small, starred)
        r["url"] = dibbs.rfq_url(r["sol"])
        r["pdf_url"] = dibbs.pdf_url(r["sol"])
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
    out.sort(key=lambda r: (-r["score"], r["due"], r["sol"]))

    # Busiest classes among open RFQs. Each is labelled with its most common item name,
    # so a vendor with an empty profile can still pick classes by recognising parts.
    by_fsc = collections.defaultdict(collections.Counter)
    for r in live:
        if r["fsc"]:
            by_fsc[r["fsc"]][r["item"].split(",")[0]] += 1
    classes = sorted(by_fsc.items(), key=lambda kv: -sum(kv[1].values()))[:14]
    groups = collections.Counter(r["fsc"][:2] for r in live if r["fsc"])

    return {
        "rows": out[:PAGE_LIMIT],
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
            self.send_json(pull(max(1, min(35, int(data.get("days") or 14)))))
        else:
            self.send_json({"error": "not found"}, 404)

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    if not store.pulled_days(store.connect()):
        print("First run: pulling the last 14 days from DIBBS (about a minute)...", flush=True)
        result = pull()
        for d in result["days"]:
            print("  %(day)s  %(rows)5d  %(status)s" % d)
        if not result["ok"]:
            print("  DIBBS pull failed: %s" % result["error"])
    print("Solicitation Browser on http://localhost:%d" % port)
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
