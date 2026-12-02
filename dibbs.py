"""DIBBS client and parser.

DIBBS has no API. The closest thing to a data dump is the daily RFQ index file
(in<YYMMDD>.txt): one fixed-width line per RFQ line item. We read that file
instead of scraping paginated HTML tables.
"""
import datetime as dt
import html
import http.cookiejar
import re
import urllib.error
import urllib.parse
import urllib.request

INDEX_URL = "https://dibbs2.bsm.dla.mil/Downloads/RFQ/Archive/in{:%y%m%d}.txt"
RFQ_URL = "https://www.dibbs.bsm.dla.mil/rfq/rfqrec.aspx?sn={}"
DATES_URL = "https://www.dibbs.bsm.dla.mil/RFQ/RfqDates.aspx?category={}"
LIST_URL = "https://www.dibbs.bsm.dla.mil/RFQ/RfqRecs.aspx?category=issue&TypeSrch=dt&Value={:%m-%d-%Y}"
GRID = "ctl00$cph1$grdRfqSearch"
HIDDEN = re.compile(r'<input type="hidden" name="([^"]+)"[^>]*value="([^"]*)"')
PDF_URL = "https://dibbs2.bsm.dla.mil/Downloads/RFQ/{}/{}.PDF"

# The last 68 characters of every line are fixed-width, so we parse from the right.
TAIL = re.compile(
    r"(\d\d)/(\d\d)/(\d\d)"  # return-by date
    r"(.{19})"  # PDF file name
    r"(\d{7})(..)"  # quantity, unit of issue
    r"(.{21})"  # item name (DIBBS cuts it short)
    r"(.{5})(.)(.)(.)(\d{3})$"  # buyer, AMSC, item type, set-aside, set-aside %
)


class DibbsError(Exception):
    pass


class NotFound(DibbsError):
    pass


class Dibbs:
    """One browser-like session: accept the DoD notice once, keep the cookies."""

    def __init__(self):
        jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def _get(self, url, data=None):
        last = None
        for attempt in range(2):  # DIBBS drops the odd connection; one retry, short timeout
            try:
                with self.opener.open(urllib.request.Request(url, data=data), timeout=12) as r:
                    return r.geturl(), r.headers.get("Content-Type", ""), r.read()
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    raise NotFound(url)
                last = e
            except (urllib.error.URLError, OSError) as e:
                last = e
        raise DibbsError("Could not reach DIBBS: %s" % last)

    def fetch(self, url):
        final, ctype, body = self._get(url)
        if b"butAgree" in body:  # the DoD notice page: post its form back with OK
            page = body.decode("latin-1")
            fields = dict(HIDDEN.findall(page))
            fields["butAgree"] = "OK"
            action = re.search(r'<form[^>]*action="([^"]+)"', page).group(1).replace("&amp;", "&")
            self._get(urllib.parse.urljoin(final, action), urllib.parse.urlencode(fields).encode())
            # The notice's redirect drops everything after the first "&" of the query,
            # so ask for the original URL again now that the session is accepted.
            final, ctype, body = self._get(url)
        if b"Request Rejected" in body[:300]:
            # DIBBS answers blocked networks with HTTP 200 and a reject page.
            raise DibbsError("The DIBBS firewall rejected this network")
        return ctype, body

    def days(self, category):
        """Dates the site itself lists: "recent" = days with a posted index file,
        "issue" = days on the live list. Asking the site beats guessing at file names."""
        _, body = self.fetch(DATES_URL.format(category))
        found = re.findall(r"TypeSrch=dt&amp;Value=(\d\d)-(\d\d)-(\d{4})", body.decode("latin-1"))
        if not found:
            raise DibbsError("The DIBBS date list did not parse")
        return sorted({dt.date(int(y), int(m), int(d)) for m, d, y in found})

    def pdf(self, sol):
        """The RFQ document, fetched inside our accepted session."""
        ctype, body = self.fetch(PDF_URL.format(sol[-1], sol))
        if "pdf" not in ctype:
            raise NotFound(sol)
        return body

    def index_file(self, day):
        """Text of the index file for one posting day, or None if none is posted."""
        try:
            ctype, body = self.fetch(INDEX_URL.format(day))
        except NotFound:
            return None
        if "text/plain" in ctype:
            return body.decode("latin-1")
        if b"File was not found" in body:
            return None
        raise DibbsError("Unexpected reply for %s (%s)" % (day, ctype))


    def issued_on(self, day):
        """RFQs issued on one day, read from the site's paged list.

        The index file for a day is posted the day after. Until then this list is the
        only source, so we walk its pages (50 rows each, ASP.NET postbacks).
        """
        url = LIST_URL.format(day)
        _, body = self.fetch(url)
        rows, seen, total = [], set(), 0
        for page_no in range(2, 200):
            page = body.decode("latin-1")
            found = re.search(r"Records Found:\s*(?:<[^>]+>\s*)*([\d,]+)", page)
            if found:  # only the first page states the count
                total = max(total, int(found.group(1).replace(",", "")))
            fresh = [r for r in parse_list(page, day.isoformat()) if (r["sol"], r["nsn"], r["pr"]) not in seen]
            seen.update((r["sol"], r["nsn"], r["pr"]) for r in fresh)
            rows += fresh
            if not fresh or len(seen) >= total:
                break
            fields = dict(HIDDEN.findall(page))
            fields.update({"__EVENTTARGET": GRID, "__EVENTARGUMENT": "Page$%d" % page_no})
            _, _, body = self._get(url, urllib.parse.urlencode(fields).encode())
        if len(seen) < 0.9 * total:  # fail loudly on a broken walk
            raise DibbsError("Live list for %s stopped at %d of %d" % (day, len(seen), total))
        return rows


SETASIDE_ALT = [("hubzone", "H"), ("disabled", "R"), ("wom", "L"), ("8(a)", "A"), ("unrestricted", "N"), ("small", "Y")]


def parse_list(page, posted):
    """Rows of one page of the site's RFQ list, in the same shape as parse_line."""
    out = []
    for tr in re.findall(r"<tr[^>]*>(?:(?!<tr).)*?lblReturnBy.*?</tr>", page, flags=re.S):
        sol = re.search(r"rfqrec\.aspx\?sn=(\w+)", tr)
        due = re.search(r'lblReturnBy"[^>]*>(\d\d)-(\d\d)-(\d{4})<', tr)
        pr = re.search(r'lblPr">\s*(\w*)\s*<br />\s*QTY:\s*(\d+)', tr)
        if not (sol and due and pr):
            continue
        ident = re.search(r'lblNsn"[^>]*>(.*?)</span>', tr, flags=re.S)
        ident = re.sub(r"<[^>]+>", "", ident.group(1)).strip() if ident else ""
        nsn = ident.replace("-", "") if re.fullmatch(r"\d{4}-\d\d-\d{3}-\d{4}", ident) else ident
        is_nsn = bool(re.fullmatch(r"\d{13}", nsn))
        item = re.search(r'lblNomenclature"[^>]*>([^<]*)<', tr)
        alt = re.search(r"alt='([^']*)' align='middle'", tr)
        alt = alt.group(1).lower() if alt else "unrestricted"
        out.append({
            "sol": sol.group(1).upper(),
            "nsn": nsn,
            "fsc": nsn[:4] if is_nsn else "",
            "pr": pr.group(1),
            "due": "%s-%s-%s" % (due.group(3), due.group(1), due.group(2)),
            "pdf": sol.group(1).upper() + ".pdf",
            "qty": int(pr.group(2)),
            "ui": "",  # the list does not show the unit; the index file fills it in next day
            "item": html.unescape(item.group(1)).strip() if item else "",
            "buyer": "",
            "amsc": "",
            "item_type": "1" if is_nsn else "2",
            "setaside": next((code for word, code in SETASIDE_ALT if word in alt), "Y"),
            "setaside_pct": 0,
            "posted": posted,
        })
    return out


def parse_line(line, posted):
    line = line.rstrip("\r\n")
    m = TAIL.search(line)
    if not m or len(line) < 100:
        return None
    mm, dd, yy, pdf, qty, ui, item, buyer, amsc, item_type, setaside, pct = m.groups()
    sol = line[:13].strip()
    ident = line[13:59].strip()
    is_nsn = bool(re.fullmatch(r"\d{13}", ident))
    return {
        "sol": sol,
        "nsn": ident,
        "fsc": ident[:4] if is_nsn else "",
        "pr": line[59:-68].strip(),
        "due": "20%s-%s-%s" % (yy, mm, dd),
        "pdf": pdf.strip(),
        "qty": int(qty),
        "ui": ui.strip(),
        "item": item.strip(),
        "buyer": buyer.strip(),
        "amsc": amsc.strip(),
        "item_type": item_type,
        "setaside": setaside,
        "setaside_pct": int(pct),
        "posted": posted,
    }


def parse_index(text, posted):
    """Parse a whole index file. Fails loudly: a page that is not RFQ data must not pass as an empty day."""
    lines = [l for l in text.splitlines() if l.strip()]
    rows = [r for r in (parse_line(l, posted) for l in lines) if r]
    if not rows or len(rows) < 0.95 * len(lines):
        raise DibbsError("Index file for %s did not parse (%d of %d lines)" % (posted, len(rows), len(lines)))
    return rows


def rfq_url(sol):
    return RFQ_URL.format(sol)


def day_from_filename(name):
    m = re.search(r"in(\d\d)(\d\d)(\d\d)\.txt$", name)
    return dt.date(2000 + int(m.group(1)), int(m.group(2)), int(m.group(3)))
