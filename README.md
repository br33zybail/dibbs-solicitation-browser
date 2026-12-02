# Solicitation Browser

Pulls the daily DLA DIBBS RFQs and ranks them for one vendor.

## Run

```
python3 app.py
```

Open http://localhost:8000. Python 3.9 or later, standard library only. Nothing to install.

The first run pulls every day DIBBS holds, about 30 (some 51,000 RFQ line items, 8,000 still open), and takes about two minutes. "Pull latest from DIBBS" fetches only the days not yet held. The picker beside it can narrow the look-back to 7 or 14 days.

## How a vendor finds their RFQs

A vendor already has a line card: the NSNs they have quoted, the supply classes they work in, the names of the parts they make. So the tool asks for that, in any format, and does the work:

1. **Paste what you sell.** The app reads NSNs (with or without dashes), 4-digit supply classes (FSC) and keywords out of free text.
2. **Every open RFQ gets a score and the reasons for it.** Exact NSN (100) beats a named class (40) beats a class next to a part you sell (25). A keyword in the item name adds 30. The reasons show beside each row, so the vendor can trust or dismiss a match at a glance.
3. **Triage teaches it.** Star an RFQ and others in the same class rise. Dismiss one and it leaves the list. Both survive later pulls.
4. **No profile yet?** The sidebar lists the busiest classes open now, named by their most common parts, with one click to add each.

Search and filters (supply group, due date, set-asides) cover the rest, and every column sorts on click. Each row links to its DIBBS page and to the RFQ PDF.

## How the data comes in

DIBBS has no API. It does post one fixed-width index file per posting day (`in<YYMMDD>.txt`). The app reads those files instead of scraping paged HTML tables: one request per day, every RFQ, stable layout.

- The app asks DIBBS which days it holds (the site's own date list) instead of guessing file names, so it reaches back as far as the site does and never requests a file that is not there.
- `dibbs.py` accepts the DoD notice once per session, fetches the file, and parses it from the right-hand edge, where the layout is fixed.
- **Today's RFQs are not in a file yet.** DIBBS posts a day's index file the day after. So for today the app walks the site's own paged list (50 rows a page, ASP.NET postbacks). When the file appears next day it replaces those rows in place, keyed on solicitation, NSN and purchase request.
- The pull fails loudly. DIBBS answers some requests with HTTP 200 and a notice or reject page, so a day only counts if at least 95% of its lines parse.
- `store.py` keeps a `pulls` table as a high-water mark. Re-pulling a day updates rows in place and keeps the vendor's stars and dismissals.
- **RFQ PDFs open through the app.** DIBBS marks its consent cookie `SameSite=Strict`, so a browser never sends it on a click from another site and the notice shows on every click. The server already holds an accepted session, so `/pdf/<solicitation>` fetches the document and hands it over. The "open on DIBBS" link stays a plain link to the real page, and DIBBS asks for its OK there.
- If DIBBS cannot be reached on first run, the app loads two bundled days from `sample/` and says so in the UI.

## Files

| File | Job |
|---|---|
| `dibbs.py` | DIBBS session, index file fetch, parser |
| `store.py` | SQLite schema and queries |
| `match.py` | Line card reader and the scoring weights |
| `app.py` | HTTP server, JSON API, pull |
| `static/index.html` | The whole front end |

## Left out on purpose

- Accounts and more than one vendor. One profile per install.
- Award history and prices. The next thing I would add: who won this NSN before, and at what price.
- Reading the RFQ PDFs (delivery terms, approved sources, drawings).
- Scheduled pulls and a daily email of new matches.
- Real paging. Views show 300 rows and a "show more" button; sorting runs on the whole view first.
