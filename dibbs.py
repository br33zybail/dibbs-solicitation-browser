"""DIBBS client and parser.

DIBBS has no API. The closest thing to a data dump is the daily RFQ index file
(in<YYMMDD>.txt): one fixed-width line per RFQ line item. We read that file
instead of scraping paginated HTML tables.
"""
import datetime as dt
import http.cookiejar
import re
import urllib.error
import urllib.parse
import urllib.request

INDEX_URL = "https://dibbs2.bsm.dla.mil/Downloads/RFQ/Archive/in{:%y%m%d}.txt"
RFQ_URL = "https://www.dibbs.bsm.dla.mil/RFQ/RfqRecs.aspx?category=sol&value={}"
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
            except (urllib.error.URLError, OSError) as e:
                last = e
        raise DibbsError("Could not reach DIBBS: %s" % last)

    def fetch(self, url):
        final, ctype, body = self._get(url)
        if b"butAgree" in body:  # the DoD notice page: post its form back with OK
            html = body.decode("latin-1")
            fields = dict(re.findall(r'<input type="hidden" name="([^"]+)"[^>]*value="([^"]*)"', html))
            fields["butAgree"] = "OK"
            action = re.search(r'<form[^>]*action="([^"]+)"', html).group(1).replace("&amp;", "&")
            final, ctype, body = self._get(
                urllib.parse.urljoin(final, action), urllib.parse.urlencode(fields).encode()
            )
        if b"Request Rejected" in body[:300]:
            # DIBBS answers blocked networks with HTTP 200 and a reject page.
            raise DibbsError("The DIBBS firewall rejected this network")
        return ctype, body

    def index_file(self, day):
        """Text of the index file for one posting day, or None if none is posted."""
        ctype, body = self.fetch(INDEX_URL.format(day))
        if "text/plain" in ctype:
            return body.decode("latin-1")
        if b"File was not found" in body:
            return None
        raise DibbsError("Unexpected reply for %s (%s)" % (day, ctype))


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


def pdf_url(sol):
    return PDF_URL.format(sol[-1], sol)


def day_from_filename(name):
    m = re.search(r"in(\d\d)(\d\d)(\d\d)\.txt$", name)
    return dt.date(2000 + int(m.group(1)), int(m.group(2)), int(m.group(3)))
