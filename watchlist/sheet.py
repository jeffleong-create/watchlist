"""Everything that reads or writes the watchlist spreadsheet.

Columns are found by header name, so people can reorder columns or add their own.
All writes go through `lock()` so the web app and the weekly update never clash, and
files are saved in place (not replaced) so cloud-drive copies keep their share links.
"""
import copy
import datetime
import fcntl
import os
import re
import shutil
import time
import zipfile
from contextlib import contextmanager

from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.formatting.rule import ColorScaleRule, FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.table import Table, TableStyleInfo

from .config import GENRES

FONT = "Arial"
LAST_ROW = 1000                       # formulas, dropdowns and colours are pre-filled down to here
STREAMING = "Streaming"               # alias for the "Streaming on (XX)" column
PENDING = "Checking…"
HDR_FONT = Font(name=FONT, bold=True, color="FFFFFF")
HDR_FILL = PatternFill("solid", start_color="1F3864")
THIN = Border(bottom=Side(style="thin", color="D9D9D9"))
RATINGS = {x / 2 for x in range(2, 11)}
RATING_WORDS = {1: "Not good", 2: "Meh", 3: "Good", 4: "Great", 5: "Amazing"}
LIKED = {"up": "👍", "down": "👎"}


def columns(cfg):
    return [("Watched", 10), ("Title", 40), ("Type", 8), (cfg.streaming_header, 30), ("Watch with", 12),
            ("Section", 28), ("Why", 45), ("Rating (1-5)", 13), ("Stars", 14), ("Can watch now?", 15),
            ("Availability notes", 45), ("Genre", 26), ("IMDb (/10)", 12), ("Letterboxd (/5)", 15), ("Runtime (min)", 13), ("Year", 13), ("Similar", 60), ("Liked", 8),
            ("Description", 60), ("Director / Creator", 28), ("Key cast", 50), ("Rated on", 14), ("Snack pairing", 45), ("On watchlist", 12), ("Watched on", 14), ("Liked on", 14), ("Watchlist on", 14),
            ("Not interested", 14), ("Comments", 50)]


# ---------------------------------------------------------------- plumbing

@contextmanager
def lock(cfg, timeout=30):
    with open(cfg.lock_file, "w") as f:
        deadline = time.time() + timeout
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.time() > deadline: raise TimeoutError("the spreadsheet is busy (an update is running), so try again shortly")
                time.sleep(0.5)
        try: yield
        finally: fcntl.flock(f, fcntl.LOCK_UN)


def excel_open(cfg):
    return os.path.exists(os.path.join(os.path.dirname(cfg.sheet), "~$" + os.path.basename(cfg.sheet)))


def backup(cfg, tag):
    """Copy the sheet into backups/. 'web' backups are once a day; others every time. Keeps the newest 20."""
    stamp = datetime.date.today().strftime("%Y%m%d") if tag == "web" else datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = os.path.join(cfg.backups_dir, f"watchlist-{stamp}-{tag}.xlsx")
    if not os.path.exists(dest): shutil.copy2(cfg.sheet, dest)
    old = sorted((os.path.join(cfg.backups_dir, f) for f in os.listdir(cfg.backups_dir) if f.endswith(".xlsx")), key=os.path.getmtime)
    for f in old[:-20]: os.remove(f)


def header_map(ws):
    col = {}
    for c in ws[1]:
        if c.value is None: continue
        name = str(c.value).strip()
        col[name] = c.column
        if name.startswith("Streaming on"): col[STREAMING] = c.column
    return col


def _load(path, tries=6):
    """Cloud drives (e.g. Google Drive streaming) can hand over a half-downloaded file for a moment, so retry."""
    for i in range(tries):
        try: return load_workbook(path)
        except (zipfile.BadZipFile, EOFError, KeyError):
            if i == tries - 1: raise RuntimeError(f"{os.path.basename(path)} is still downloading or syncing from your cloud "
                                                  "drive. Wait a moment and reload") from None
            time.sleep(2)


def open_book(cfg, writing=True):
    if writing and excel_open(cfg): raise RuntimeError(f"{os.path.basename(cfg.sheet)} is open in Excel, so close it and try again")
    wb = _load(cfg.sheet)
    ws = wb["Watchlist"]
    col = header_map(ws)
    for name, width in (("Rated on", 14), ("Snack pairing", 45), ("On watchlist", 12),       # added in later versions
                        ("Watched on", 14), ("Liked on", 14), ("Watchlist on", 14), ("Not interested", 14), ("Comments", 50),
                        ("Runtime (min)", 13), ("Year", 13), ("Similar", 60)):
        if not writing or name in col: continue
        c = ws.cell(1, ws.max_column + 1, name)
        c.font, c.fill = HDR_FONT, HDR_FILL
        ws.column_dimensions[c.column_letter].width = width
        col = header_map(ws)
        t = ws.tables.get("Watchlist")
        if t: t.ref = re.sub(r":[A-Z]+(\d+)$", lambda m: f":{c.column_letter}{m.group(1)}", t.ref)
    return wb, ws, col


def last_row(ws, col):
    return max([1] + [r for r in range(2, ws.max_row + 1) if ws.cell(r, col["Title"]).value])


def find_row(ws, col, title):
    for r in range(2, ws.max_row + 1):
        if ws.cell(r, col["Title"]).value == title: return r
    raise KeyError(f"{title!r} isn't in the spreadsheet")


def split(v):
    return [x.strip() for x in str(v or "").split(",") if x.strip()]


def _iso(v):
    if isinstance(v, datetime.datetime): return v.isoformat(timespec="minutes")
    if isinstance(v, datetime.date): return v.isoformat()
    return None


COMMENT_RE = re.compile(r"^\[(\d{1,2} \w{3} \d{4},? \d{1,2}:\d{2})\]\s*(.*)$")


def parse_comments(v):
    """Comments cell: one per line, "[26 Nov 2026 12:45] text". Lines without a date still show."""
    out = []
    for line in str(v or "").splitlines():
        if not line.strip(): continue
        m = COMMENT_RE.match(line.strip())
        out.append({"when": m.group(1), "text": m.group(2)} if m else {"when": "", "text": line.strip()})
    return out


def num(v):
    try: return float(v)
    except (TypeError, ValueError): return None


def availability(cfg, services):
    joined = " | ".join(services)
    if any(s in joined for s in cfg["my_services"]): return "yes"
    if any(s in joined for s in cfg.free): return "free"
    return "no"


def _extend_table(ws, last):
    t = ws.tables["Watchlist"]
    t.ref = re.sub(r"\d+$", str(max(last, 2)), t.ref)


# ---------------------------------------------------------------- formulas

def stars_formula(r, rc):
    return f'=IF({rc}{r}="","",REPT("★",INT({rc}{r}))&IF(MOD({rc}{r},1)>=0.5,"½","")&REPT("☆",5-ROUNDUP({rc}{r},0)))'


def canwatch_formula(cfg, r, tc, sc):
    def any_of(names):
        arr = ",".join('"' + n.replace('"', "") + '"' for n in names)
        return f"SUMPRODUCT(--ISNUMBER(SEARCH({{{arr}}},{sc}{r})))>0"
    inner = f'IF({any_of(cfg.free)},"Free","No")' if cfg.free else '"No"'
    yes = any_of(cfg["my_services"]) if cfg["my_services"] else "FALSE"
    return f'=IF({tc}{r}="","",IF({yes},"Yes",{inner}))'


def refresh_formulas(cfg):
    """Rewrite the Stars and Can-watch-now formulas, e.g. after changing your services in the config."""
    from openpyxl.utils import get_column_letter as L
    with lock(cfg):
        wb, ws, col = open_book(cfg)
        rc, tc, sc = L(col["Rating (1-5)"]), L(col["Title"]), L(col[STREAMING])
        for r in range(2, LAST_ROW + 1):
            if "Stars" in col: ws.cell(r, col["Stars"]).value = stars_formula(r, rc)
            if "Can watch now?" in col: ws.cell(r, col["Can watch now?"]).value = canwatch_formula(cfg, r, tc, sc)
        wb.save(cfg.sheet)


# ---------------------------------------------------------------- create a new spreadsheet

def create(cfg, starter=()):
    """Build a fresh, empty (or starter-filled) watchlist spreadsheet from the config."""
    from openpyxl.utils import get_column_letter as L
    os.makedirs(os.path.dirname(cfg.sheet), exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "Watchlist"
    cols = columns(cfg)
    for i, (name, width) in enumerate(cols, start=1):
        c = ws.cell(1, i, name)
        c.font, c.fill, c.alignment = HDR_FONT, HDR_FILL, Alignment(vertical="center", horizontal="center" if width <= 15 else None)
        ws.column_dimensions[L(i)].width = width
    col = header_map(ws)
    ws.freeze_panes = "C2"
    tips = {
        cfg.streaming_header: f"Subscription and free streaming in {cfg.region_name}. Rent/buy isn't included. Updated by the weekly check.",
        "Rating (1-5)": "Rate after watching:\n" + "\n".join(f"{k} = {v}" for k, v in RATING_WORDS.items()) + "\nHalf stars OK (e.g. 4.5)",
        "Can watch now?": f"Yes = on {', '.join(cfg['my_services']) or 'your services'}\nFree = on a free service ({', '.join(cfg.free) or 'none set'})\nNo = needs another service, or rent/buy",
        "Liked": "Did you like it? 👍 or 👎, separate from the rating.",
        "IMDb (/10)": "IMDb user rating. Filled in automatically.",
        "Letterboxd (/5)": "Letterboxd average. n/a = not on Letterboxd (most ongoing TV series aren't).",
    }
    for name, tip in tips.items(): ws.cell(1, col[name]).comment = Comment(tip, cfg["title"])

    rc, tc, sc = L(col["Rating (1-5)"]), L(col["Title"]), L(col[STREAMING])
    for r in range(2, LAST_ROW + 1):
        ws.cell(r, col["Stars"]).value = stars_formula(r, rc)
        ws.cell(r, col["Can watch now?"]).value = canwatch_formula(cfg, r, tc, sc)
        for c in range(1, len(cols) + 1):
            cell = ws.cell(r, c)
            cell.font = Font(name=FONT, color="0000FF" if c == col["Rating (1-5)"] else "C9A227" if c == col["Stars"] else None)
            wrap = cols[c - 1][0] in ("Why", "Availability notes", "Description", "Key cast", cfg.streaming_header, "Genre")
            centre = cols[c - 1][1] <= 15
            cell.alignment = Alignment(vertical="top", wrap_text=wrap, horizontal="center" if centre else None)

    last_col = L(len(cols))
    def dv(ref, **kw):
        d = DataValidation(allow_blank=True, **kw); d.add(ref); ws.add_data_validation(d)
    dv(f"{L(col['Watched'])}2:{L(col['Watched'])}{LAST_ROW}", type="list", formula1='"Yes,Watching"')
    dv(f"{L(col['Type'])}2:{L(col['Type'])}{LAST_ROW}", type="list", formula1='"TV,Movie"')
    dv(f"{L(col['Watch with'])}2:{L(col['Watch with'])}{LAST_ROW}", type="list",
       formula1='"' + ",".join(x.replace(",", " ") for x in cfg.who_options) + '"')
    dv(f"{rc}2:{rc}{LAST_ROW}", type="custom", formula1=f"AND(ISNUMBER({rc}2),{rc}2>=1,{rc}2<=5,MOD({rc}2*2,1)=0)",
       showErrorMessage=True, errorTitle="Invalid rating", error="Enter 1 to 5, in steps of 0.5.",
       showInputMessage=True, promptTitle="Rating", prompt="1 = Not good … 5 = Amazing. Half stars OK.")
    dv(f"{L(col['Liked'])}2:{L(col['Liked'])}{LAST_ROW}", type="list", formula1='"👍,👎"')
    dv(f"{L(col['On watchlist'])}2:{L(col['On watchlist'])}{LAST_ROW}", type="list", formula1='"Yes"')

    wc, wwc, cw, lk = L(col["Watched"]), L(col["Watch with"]), L(col["Can watch now?"]), L(col["Liked"])
    fill = lambda c: PatternFill("solid", start_color=c, end_color=c)
    rng = f"A2:{last_col}{LAST_ROW}"
    ws.conditional_formatting.add(rng, FormulaRule(formula=[f'${wc}2="Yes"'], font=Font(color="808080", strike=True), fill=fill("F2F2F2")))
    ws.conditional_formatting.add(rng, FormulaRule(formula=[f'${wc}2="Watching"'], font=Font(bold=True), fill=fill("FFF4CC")))
    if cfg.partner:
        ws.conditional_formatting.add(rng, FormulaRule(formula=[f'${wwc}2="{cfg.partner}"'], fill=fill("FCE4EC")))
        ws.conditional_formatting.add(rng, FormulaRule(formula=[f'${wwc}2="{cfg.both}"'], fill=fill("E8F5E9")))
    for val, bg, fg in (("Yes", "C6EFCE", "006100"), ("Free", "DDEBF7", "1F4E78"), ("No", "FFC7CE", "9C0006")):
        ws.conditional_formatting.add(f"{cw}2:{cw}{LAST_ROW}", FormulaRule(formula=[f'${cw}2="{val}"'], fill=fill(bg), font=Font(color=fg, bold=True)))
    ws.conditional_formatting.add(f"{lk}2:{lk}{LAST_ROW}", FormulaRule(formula=[f'${lk}2="👍"'], fill=fill("C6EFCE")))
    ws.conditional_formatting.add(f"{lk}2:{lk}{LAST_ROW}", FormulaRule(formula=[f'${lk}2="👎"'], fill=fill("FFC7CE")))
    for name, lo, mid, hi in (("IMDb (/10)", 6, 7.5, 9), ("Letterboxd (/5)", 2.75, 3.6, 4.4)):
        c = L(col[name])
        ws.conditional_formatting.add(f"{c}2:{c}{LAST_ROW}", ColorScaleRule(start_type="num", start_value=lo, start_color="F8CBAD",
                                      mid_type="num", mid_value=mid, mid_color="FFF2CC", end_type="num", end_value=hi, end_color="A9D08E"))

    t = Table(displayName="Watchlist", ref=f"A1:{last_col}2")
    t.tableStyleInfo = TableStyleInfo(name="TableStyleLight1", showRowStripes=False)
    ws.add_table(t)
    _summary(wb.create_sheet("Summary"), cfg, col)

    r = 1
    for item in starter:
        r += 1
        _write_row(ws, col, r, {"Title": item["title"], "Type": item["type"], STREAMING: "Not checked yet", "Watch with": cfg.me,
                                "Section": "Starter picks", "Why": item.get("why"), "Genre": ", ".join(item.get("genres", [])),
                                "Description": item.get("description"), "Director / Creator": ", ".join(item.get("creators", [])),
                                "Key cast": ", ".join(item.get("cast", [])), "Snack pairing": item.get("snacks")})
    _extend_table(ws, r)
    wb.save(cfg.sheet)


def _summary(s, cfg, col):
    from openpyxl.utils import get_column_letter as L
    W = lambda name, rows=LAST_ROW: f"Watchlist!${L(col[name])}$2:${L(col[name])}${rows}"
    body, bold = Font(name=FONT), Font(name=FONT, bold=True)
    def head(row, c0, labels):
        for i, v in enumerate(labels):
            c = s.cell(row, c0 + i, v); c.font, c.fill = HDR_FONT, HDR_FILL
    s["A1"] = f"{cfg['title']} summary"; s["A1"].font = Font(name=FONT, bold=True, size=14)
    head(3, 1, ["", "Total", "Watched", "To watch"])
    groups = [("All", None, None), ("TV", "Type", "TV"), ("Movies", "Type", "Movie")] + [(p, "Watch with", p) for p in cfg.who_options]
    for i, (label, cname, val) in enumerate(groups, start=4):
        s.cell(i, 1, label).font = body
        if cname is None:
            s.cell(i, 2, f'=COUNTA({W("Title")})'); s.cell(i, 3, f'=COUNTIF({W("Watched")},"Yes")')
        else:
            s.cell(i, 2, f'=COUNTIFS({W(cname)},"{val}",{W("Title")},"<>")'); s.cell(i, 3, f'=COUNTIFS({W(cname)},"{val}",{W("Watched")},"Yes")')
        s.cell(i, 4, f"=B{i}-C{i}")
        for c in (2, 3, 4): s.cell(i, c).font = body
    pr = 4 + len(groups)
    s.cell(pr, 1, "Watched %").font = bold
    s.cell(pr, 2, "=IF(B4=0,0,C4/B4)").number_format = "0%"

    head(3, 6, ["Rating", "Titles"])
    for row, n in zip(range(4, 9), [5, 4, 3, 2, 1]):
        s.cell(row, 6, f"{n} {RATING_WORDS[n]}").font = body
        s.cell(row, 7, f'=COUNTIF({W("Rating (1-5)")},5)' if n == 5 else
               f'=COUNTIFS({W("Rating (1-5)")},">={n}",{W("Rating (1-5)")},"<{n + 1}")').font = body
    s["F9"], s["G9"] = "Rated", f'=COUNT({W("Rating (1-5)")})'
    s["F10"], s["G10"] = "Average", f'=IF(G9=0,"-",AVERAGE({W("Rating (1-5)")}))'
    s["G10"].number_format = "0.0"

    head(3, 9, ["Can watch now?", "Titles", "Not yet watched"])
    for row, v in zip((4, 5, 6), ("Yes", "Free", "No")):
        s.cell(row, 9, v); s.cell(row, 10, f'=COUNTIF({W("Can watch now?")},"{v}")')
        s.cell(row, 11, f'=COUNTIFS({W("Can watch now?")},"{v}",{W("Watched")},"<>Yes")')
    s["I8"], s["J8"] = "Last checked", "never"
    s["I10"], s["J10"] = "👍 Liked", f'=COUNTIF({W("Liked")},"👍")'
    s["I11"], s["J11"] = "👎 Not for me", f'=COUNTIF({W("Liked")},"👎")'

    head(3, 13, ["Genre", "Titles", "Not yet watched"])
    for i, g in enumerate(GENRES, start=4):
        s.cell(i, 13, g); s.cell(i, 14, f'=COUNTIF({W("Genre")},"*{g}*")')
        s.cell(i, 15, f'=COUNTIFS({W("Genre")},"*{g}*",{W("Watched")},"<>Yes")')

    notes = ["How to use",
             "• Easiest: use the web page (see README). Or edit the Watchlist sheet directly.",
             "• Mark watched with \"Yes\" in column A (or \"Watching\" while you're partway through). Rate 1–5 (half stars OK) and 👍/👎 separately.",
             "• Add a title in the first empty row. Leave the streaming column empty and the weekly check fills it, plus genre, ratings, description and cast.",
             f"• Can watch now? Yes = on {', '.join(cfg['my_services']) or 'your services'}. Free = {', '.join(cfg.free) or 'free services'}. No = needs another service or rent/buy."]
    for j, t in enumerate(notes, start=pr + 3): s.cell(j, 1, t)
    for row in s.iter_rows():
        for c in row:
            if c.value is not None and c.font != HDR_FONT and not c.font.bold and c.row != 1: c.font = body
    s.cell(pr + 3, 1).font = bold
    for c, w in zip("ABCDEFGHIJKLMNO", (14, 10, 10, 10, 3, 14, 10, 3, 16, 10, 16, 3, 14, 10, 16)): s.column_dimensions[c].width = w


def _write_row(ws, col, r, values):
    for name, v in values.items():
        if name in col: ws.cell(r, col[name]).value = v


# ---------------------------------------------------------------- reading

def read_items(cfg):
    wb, ws, col = open_book(cfg, writing=False)
    g = lambda row, name: row[col[name] - 1].value if name in col else None
    items = []
    for row in ws.iter_rows(min_row=2, max_row=last_row(ws, col)):
        title = g(row, "Title")
        if not title: continue
        stream = g(row, STREAMING)
        services = split(stream)
        lb = g(row, "Letterboxd (/5)")
        items.append({
            "title": str(title), "type": g(row, "Type") or "Movie",
            "watched": str(g(row, "Watched") or "").strip().lower() == "yes",
            "watching": str(g(row, "Watched") or "").strip().lower() == "watching",
            "services": services, "avail": availability(cfg, services), "pending": stream == PENDING,
            "with": g(row, "Watch with") or cfg.me, "section": g(row, "Section") or "", "why": g(row, "Why") or "",
            "rating": num(g(row, "Rating (1-5)")), "notes": g(row, "Availability notes") or "",
            "genres": split(g(row, "Genre")), "imdb": g(row, "IMDb (/10)"),
            "letterboxd": None if isinstance(lb, str) and lb.startswith("n/a") else lb,
            "notOnLetterboxd": isinstance(lb, str) and lb == NO_LB,
            "liked": {"👍": "up", "👎": "down"}.get(str(g(row, "Liked") or "").strip()),
            "description": g(row, "Description") or "", "creators": split(g(row, "Director / Creator")),
            "cast": split(g(row, "Key cast")),
            "runtime": g(row, "Runtime (min)") if isinstance(g(row, "Runtime (min)"), (int, float)) else None,
            "year": str(g(row, "Year")).replace(".0", "") if g(row, "Year") not in (None, "") else None,
            "similar": parse_similar(g(row, "Similar")),
            "ratedOn": _iso(g(row, "Rated on")),
            "snacks": g(row, "Snack pairing") or "",
            "onWatchlist": str(g(row, "On watchlist") or "").strip().lower() == "yes",
            "comments": parse_comments(g(row, "Comments")),
            "notInterested": bool(g(row, "Not interested")), "notInterestedOn": _iso(g(row, "Not interested")),
            "watchedOn": _iso(g(row, "Watched on")), "likedOn": _iso(g(row, "Liked on")), "watchlistOn": _iso(g(row, "Watchlist on")),
        })
    last = "never"
    if "Summary" in wb.sheetnames:
        s = wb["Summary"]
        for row in s.iter_rows():
            for c in row:
                if c.value == "Last checked": last = s.cell(c.row, c.column + 1).value or "never"
    return items, last


NO_LB = "n/a (not on Letterboxd)"


def format_similar(recs):
    """[{"title", "type", "year"}] → "Zodiac (Movie, 2007); Mindhunter (TV, 2017)" for the Similar column."""
    out = []
    for r in recs or []:
        t = " ".join(str(r.get("title") or "").split()).replace(";", ",")
        if not t: continue
        bits = [x for x in (r.get("type") if r.get("type") in ("Movie", "TV") else None, str(r.get("year") or "").strip()) if x]
        out.append(f"{t} ({', '.join(bits)})" if bits else t)
    return "; ".join(out[:6]) or None


def parse_similar(v):
    out = []
    for part in str(v or "").split(";"):
        m = re.match(r"\s*(.+?)\s*(?:\((Movie|TV)?(?:,\s*)?([^)]*)\))?\s*$", part)
        if m and m.group(1): out.append({"title": m.group(1), "type": m.group(2), "year": (m.group(3) or "").strip() or None})
    return out


def missing(v):
    """Empty, or the old movies-only placeholder for TV (Letterboxd is now looked up for shows too)."""
    return v in (None, "") or v == "n/a (TV)"


NEED_FIELDS = {"genres": "Genre", "imdb": "IMDb (/10)", "letterboxd": "Letterboxd (/5)", "description": "Description",
               "directors": "Director / Creator", "cast": "Key cast", "snacks": "Snack pairing", "runtime": "Runtime (min)",
               "year": "Year", "similar": "Similar"}


def unwatched(cfg, limit=None, everything=False):
    """Titles for the weekly check (everything=True includes watched ones), with which detail fields are still empty."""
    _, ws, col = open_book(cfg, writing=False)
    out = []
    for r in range(2, last_row(ws, col) + 1):
        title = ws.cell(r, col["Title"]).value
        if not title or (not everything and str(ws.cell(r, col["Watched"]).value or "").strip().lower() == "yes"): continue
        kind = ws.cell(r, col["Type"]).value or "Movie"
        need = [k for k, name in NEED_FIELDS.items() if name in col and missing(ws.cell(r, col[name]).value)]
        out.append({"title": title, "type": kind, "current": ws.cell(r, col[STREAMING]).value or "", "need": need})
    return out[:limit] if limit else out


# ---------------------------------------------------------------- writing

def _stamp(ws, col, r, name, on):
    """Record when a title was added to a tab (watched / liked / watchlist), or clear it when removed."""
    if name not in col: return
    c = ws.cell(r, col[name])
    c.value = datetime.datetime.now().replace(second=0, microsecond=0) if on else None
    c.number_format = "d mmm yyyy"


def edit(cfg, title, changes):
    """changes may hold watched (bool), rating (1-5 in halves or None), liked ('up'/'down'/None)."""
    if changes.get("rating") is not None and changes["rating"] not in RATINGS: raise ValueError("rating must be 1–5 in half steps")
    if changes.get("liked") not in (None, *LIKED): raise ValueError("liked must be up, down or empty")
    with lock(cfg, 15):
        wb, ws, col = open_book(cfg)
        backup(cfg, "web")
        r = find_row(ws, col, title)
        was = {"watched": str(ws.cell(r, col["Watched"]).value or "").strip().lower() == "yes",
               "liked": ws.cell(r, col["Liked"]).value if "Liked" in col else None,
               "watchlist": str(ws.cell(r, col["On watchlist"]).value or "").strip().lower() == "yes" if "On watchlist" in col else False}
        if "watched" in changes and bool(changes["watched"]) != was["watched"]: _stamp(ws, col, r, "Watched on", changes["watched"])
        if "liked" in changes and LIKED.get(changes["liked"]) != was["liked"]: _stamp(ws, col, r, "Liked on", changes["liked"] is not None)
        if "watchlist" in changes and bool(changes["watchlist"]) != was["watchlist"]: _stamp(ws, col, r, "Watchlist on", changes["watchlist"])
        if ("addComment" in changes or "deleteComment" in changes) and "Comments" in col:
            cell = ws.cell(r, col["Comments"])
            lines = [l for l in str(cell.value or "").splitlines() if l.strip()]
            if changes.get("addComment"):
                text = " ".join(str(changes["addComment"]).split())[:1000]   # one line per comment
                if text: lines.append(f"[{datetime.datetime.now():%-d %b %Y %H:%M}] {text}")
            if changes.get("deleteComment") is not None:
                i = int(changes["deleteComment"])
                if not 0 <= i < len(lines): raise ValueError("that comment no longer exists, so reload the page")
                del lines[i]
            cell.value = "\n".join(lines) or None
            cell.alignment = Alignment(vertical="top", wrap_text=True)
        if "notInterested" in changes and "Not interested" in col:   # the date you passed on it (blank = interested)
            _stamp(ws, col, r, "Not interested", changes["notInterested"])
            if changes["notInterested"] and "On watchlist" in col:
                ws.cell(r, col["On watchlist"]).value = None
                _stamp(ws, col, r, "Watchlist on", False)
        if "watching" in changes and str(ws.cell(r, col["Watched"]).value or "").lower() != "yes":
            ws.cell(r, col["Watched"]).value = "Watching" if changes["watching"] else None
        if "watched" in changes: ws.cell(r, col["Watched"]).value = "Yes" if changes["watched"] else None
        if "rating" in changes:
            v = changes["rating"]
            cell = ws.cell(r, col["Rating (1-5)"])
            if num(cell.value) != v:                     # remember when it was (re)rated, for "recently rated" sorting
                stamp = ws.cell(r, col["Rated on"])
                stamp.value = datetime.datetime.now().replace(second=0, microsecond=0) if v is not None else None
                stamp.number_format = "d mmm yyyy"
            cell.value = None if v is None else int(v) if v == int(v) else v
        if "liked" in changes and "Liked" in col: ws.cell(r, col["Liked"]).value = LIKED.get(changes["liked"])
        if changes.get("watched") and not was["watched"] and "watchlist" not in changes and was["watchlist"]:
            changes["watchlist"] = False                  # watched it: it comes off the watchlist (re-add it to rewatch)
            _stamp(ws, col, r, "Watchlist on", False)
        if "watchlist" in changes: ws.cell(r, col["On watchlist"]).value = "Yes" if changes["watchlist"] else None
        wb.save(cfg.sheet)


def add(cfg, title, kind, who, why=None, status=None):
    """status: None = want to watch, "watching" = currently watching, "watched" = already watched."""
    title = " ".join(str(title or "").split())
    if not title or len(title) > 120: raise ValueError("enter a title (up to 120 characters)")
    if kind not in ("TV", "Movie"): raise ValueError("type must be TV or Movie")
    if who not in cfg.who_options: raise ValueError(f"watch with must be one of {', '.join(cfg.who_options)}")
    if status not in (None, "", "watching", "watched"): raise ValueError("status must be watching, watched or empty")
    with lock(cfg, 15):
        wb, ws, col = open_book(cfg)
        backup(cfg, "web")
        last = last_row(ws, col)
        for r in range(2, last + 1):
            existing = str(ws.cell(r, col["Title"]).value or "")
            if existing.strip().lower() == title.lower(): raise FileExistsError(f"{existing} is already on your list")
        new = last + 1
        if last >= 2:                                      # copy the look of the row above
            for c in range(1, ws.max_column + 1):
                src, dst = ws.cell(last, c), ws.cell(new, c)
                if src.has_style:
                    dst.font, dst.border, dst.alignment = copy.copy(src.font), copy.copy(src.border), copy.copy(src.alignment)
                    dst.number_format = src.number_format
        for name in ("Watched", "Rating (1-5)", "Availability notes", "Liked", "Rated on", "On watchlist", "Watched on",
                     "Liked on", "Watchlist on", "Not interested", "Comments", *NEED_FIELDS.values()):
            if name in col: ws.cell(new, col[name]).value = None
        if status == "watched": _stamp(ws, col, new, "Watched on", True)
        if not status: _stamp(ws, col, new, "Watchlist on", True)
        _write_row(ws, col, new, {"Title": title, "Type": kind, STREAMING: PENDING, "Watch with": who,
                                  "Section": "Added from web", "Why": (why or "").strip()[:300] or None,
                                  "Watched": {"watching": "Watching", "watched": "Yes"}.get(status or ""),
                                  "On watchlist": None if status else "Yes"})
        _extend_table(ws, new)
        wb.save(cfg.sheet)
    return title


def remove(cfg, title):
    """Delete a title's row, then re-point the per-row formulas of the rows that moved up."""
    with lock(cfg, 15):
        wb, ws, col = open_book(cfg)
        backup(cfg, "web")
        last = last_row(ws, col)
        r = find_row(ws, col, title)
        bottom = ws.max_row
        template = {c: ws.cell(bottom, c).value for c in range(1, ws.max_column + 1)
                    if isinstance(ws.cell(bottom, c).value, str) and ws.cell(bottom, c).value.startswith("=")}
        ws.delete_rows(r)
        for row in range(r, bottom):                       # each moved row still refers to its old row number
            for c in range(1, ws.max_column + 1):
                v = ws.cell(row, c).value
                if isinstance(v, str) and v.startswith("="):
                    ws.cell(row, c).value = re.sub(rf"(?<![A-Z$])([A-Z]{{1,2}}){row + 1}(?!\d)", rf"\g<1>{row}", v)
        for c, f in template.items(): ws.cell(bottom, c).value = f
        _extend_table(ws, last - 1)
        wb.save(cfg.sheet)


def fill(ws, col, r, info, kind, only_empty):
    """Write looked-up details into a row. only_empty=True never overwrites what's already there."""
    def put(name, value):
        if name not in col or value in (None, "", []): return
        cell = ws.cell(r, col[name])
        if only_empty and not missing(cell.value): return
        cell.value = value
    put("Genre", ", ".join(info.get("genres") or []) or None)
    put("IMDb (/10)", info.get("imdb"))
    # movies are always on Letterboxd, so a gap is retried; a show it doesn't list is marked so it isn't looked up again
    put("Letterboxd (/5)", info.get("letterboxd") if info.get("letterboxd") is not None or kind == "Movie" or "letterboxd" not in info
        else NO_LB)
    put("Description", (info.get("description") or "").strip()[:300] or None)
    put("Director / Creator", ", ".join(str(x).strip() for x in (info.get("directors") or [])[:3]) or None)
    put("Key cast", ", ".join(str(x).strip() for x in (info.get("cast") or [])[:4]) or None)
    rt = info.get("runtime")
    put("Runtime (min)", round(rt) if isinstance(rt, (int, float)) and 5 <= rt <= 400 else None)
    yr = str(info.get("year") or "").strip().replace("-", "–").replace("Present", "present")
    put("Similar", format_similar(info.get("similar")))
    put("Year", yr if re.fullmatch(r"(19|20)\d\d(–((19|20)\d\d|present))?|Coming (19|20)\d\d", yr) else None)
    put("Snack pairing", (info.get("snacks") or "").strip()[:150] or None)


def apply_lookup(cfg, title, info):
    """Store the one-title lookup made when a title is added from the web page."""
    with lock(cfg, 60):
        wb, ws, col = open_book(cfg)
        try: r = find_row(ws, col, title)
        except KeyError: return
        kind = ws.cell(r, col["Type"]).value or "Movie"
        if info:
            sv = [x for x in info.get("services") or [] if x]
            ws.cell(r, col[STREAMING]).value = ", ".join(sv) if sv else "Rent/buy only"
            note = (info.get("note") or "").strip()
            if info.get("confidence") == "low": note = (note.rstrip(".") + ". " if note else "") + "Low confidence, check JustWatch."
            ws.cell(r, col["Availability notes"]).value = note or None
            fill(ws, col, r, info, kind, only_empty=False)
        elif ws.cell(r, col[STREAMING]).value == PENDING:
            ws.cell(r, col[STREAMING]).value = "Not checked yet"      # the weekly check will fill it in
        wb.save(cfg.sheet)


SUGGESTED = "Suggested for you"


def taste(cfg):
    """Your taste for the suggestion prompt, newest first: loved, chosen to watch, didn't enjoy, not interested,
    plus every title already on the list (never suggested again)."""
    items, _ = read_items(cfg)
    desc = lambda i, extra="": f'{i["title"]} ({i["type"]}{", " + ", ".join(i["genres"]) if i["genres"] else ""}{extra})'
    newest = lambda xs, key: sorted(xs, key=lambda i: i[key] or "", reverse=True)
    rated = newest([i for i in items if i["rating"] is not None or i["liked"]], "ratedOn")
    loved = [desc(i, (f", {i['rating']}/5" if i["rating"] is not None else "") + (", 👍" if i["liked"] == "up" else ""))
             for i in rated if (i["rating"] or 0) >= 4 or i["liked"] == "up"]
    disliked = [desc(i, (f", {i['rating']}/5" if i["rating"] is not None else "") + (", 👎" if i["liked"] == "down" else ""))
                for i in rated if (i["rating"] is not None and i["rating"] <= 2.5) or i["liked"] == "down"]
    # chose to watch it (watchlist / watching / watched without a verdict yet): interest, not yet a verdict
    wanted = [desc(i, ", watching now" if i["watching"] else ", watched" if i["watched"] else ", on watchlist")
              for i in newest([i for i in items if (i["onWatchlist"] or i["watching"] or i["watched"]) and i["rating"] is None
                               and not i["liked"] and not i["notInterested"]], "watchlistOn")]
    passed = [desc(i) for i in newest([i for i in items if i["notInterested"]], "notInterestedOn")]
    # your own words on a title, with where it stands for you, newest comment first
    def when(c):
        try: return datetime.datetime.strptime(c["when"], "%d %b %Y %H:%M")
        except (ValueError, TypeError, KeyError): return datetime.datetime.min
    def stands(i):
        return ("loved" if (i["rating"] or 0) >= 4 or i["liked"] == "up" else
                "didn't enjoy" if (i["rating"] is not None and i["rating"] <= 2.5) or i["liked"] == "down" else
                "not interested" if i["notInterested"] else "watching" if i["watching"] else
                "watched" if i["watched"] else "on watchlist" if i["onWatchlist"] else "not started")
    commented = sorted((i for i in items if i["comments"]), key=lambda i: max(map(when, i["comments"])), reverse=True)
    notes = [desc(i, f", {stands(i)}" + (f", {i['rating']}/5" if i["rating"] is not None else "")) + ": "
             + " / ".join(f'"{c["text"].strip()[:200]}"' for c in i["comments"][-3:]) for i in commented]
    from . import taste as taste_mod
    prof = taste_mod.profile(items)
    scored = sorted(prof["titles"], key=lambda t: -abs(t[1]))
    formula = [f'{i["title"]} ({i["type"]}): {"+" if w > 0 else ""}{w:g} = ' + " ".join(f"{k} {'+' if v > 0 else ''}{v:g}" for k, v in parts.items())
               for i, w, parts in scored[:40]]
    return {"loved": loved[:30], "wanted": wanted[:25], "disliked": disliked[:20], "passed": passed[:30],
            "comments": notes[:30], "formula": formula, "profile": taste_mod.summary(prof), "existing": [i["title"] for i in items]}


def add_suggestions(cfg, recs):
    """Append new suggested titles (fully filled in). Skips anything already on the list. Returns titles added."""
    norm = lambda t: re.sub(r"[^a-z0-9]", "", str(t).lower())
    added = []
    with lock(cfg, 60):
        wb, ws, col = open_book(cfg)
        backup(cfg, "suggest")
        last = last_row(ws, col)
        have = {norm(ws.cell(r, col["Title"]).value) for r in range(2, last + 1)}
        for rec in recs:
            title, kind = " ".join(str(rec.get("title") or "").split()), rec.get("type")
            if not title or kind not in ("TV", "Movie") or norm(title) in have: continue
            new = last + 1
            if last >= 2:
                for c in range(1, ws.max_column + 1):
                    src, dst = ws.cell(last, c), ws.cell(new, c)
                    if src.has_style:
                        dst.font, dst.border, dst.alignment = copy.copy(src.font), copy.copy(src.border), copy.copy(src.alignment)
                        dst.number_format = src.number_format
            for name in ("Watched", "Rating (1-5)", "Availability notes", "Liked", "Rated on", "On watchlist", "Watched on",
                         "Liked on", "Watchlist on", "Not interested", "Comments", *NEED_FIELDS.values()):
                if name in col: ws.cell(new, col[name]).value = None
            sv = [x for x in rec.get("services") or [] if x]
            because = ", ".join(rec.get("because") or [])
            why = (rec.get("why") or "").strip()
            _write_row(ws, col, new, {"Title": title, "Type": kind, STREAMING: ", ".join(sv) if sv else "Rent/buy only",
                                      "Watch with": cfg.me, "Section": SUGGESTED,
                                      "Why": (f"{why} (because you liked {because})" if because else why)[:300] or None})
            fill(ws, col, new, rec, kind, only_empty=False)
            last = new; have.add(norm(title)); added.append(title)
        _extend_table(ws, last)
        if added: wb.save(cfg.sheet)
    return added


def fill_facts(cfg, find, log=print):
    """Fill empty Runtime (min) and Year cells from free sources, and re-check shows marked "…–present" (they end).
    find(title, kind, directors, cast) returns {"minutes", "year"}, either optional."""
    _, ws, col = open_book(cfg, writing=False)
    cell = lambda r, name: ws.cell(r, col[name]).value if name in col else None
    todo = []
    for r in range(2, last_row(ws, col) + 1):
        title, kind = cell(r, "Title"), cell(r, "Type") or "Movie"
        if not title: continue
        yr = str(cell(r, "Year") or "")
        need_rt, need_yr = missing(cell(r, "Runtime (min)")), missing(cell(r, "Year")) or yr.endswith("present") or yr.startswith("Coming")
        if need_rt or need_yr:
            todo.append((str(title), kind, split(cell(r, "Director / Creator")), split(cell(r, "Key cast")), need_rt, need_yr))
    found, pending = {"minutes": 0, "year": 0}, {}

    def save():                                   # in batches, so a long run keeps what it has found so far
        if not pending: return
        with lock(cfg, 60):
            wb, ws2, col2 = open_book(cfg)
            for t, vals in pending.items():
                try: r = find_row(ws2, col2, t)
                except KeyError: continue
                for name, v in vals.items(): ws2.cell(r, col2[name]).value = v
            wb.save(cfg.sheet)
        pending.clear()
    for title, kind, directors, cast, need_rt, need_yr in todo:
        try: f = find(title, kind, directors, cast) or {}
        except Exception: f = {}
        vals = {}
        if need_rt and f.get("minutes"): vals["Runtime (min)"] = f["minutes"]; found["minutes"] += 1
        if need_yr and f.get("year"): vals["Year"] = f["year"]; found["year"] += 1
        if vals: pending[title] = vals
        if len(pending) >= 10: save()
    save()
    log(f"Runtimes/years: checked {len(todo)}, filled {found['minutes']} runtimes and {found['year']} years")
    return found


def fill_similar(cfg, find, batch=25, log=print):
    """Fill empty Similar cells, `batch` titles per lookup. find(list of {"title","type","year"}) → {title: [recs]}."""
    items, _ = read_items(cfg)
    todo = [{"title": i["title"], "type": i["type"], "year": i["year"]} for i in items if not i["similar"]]
    filled = 0
    for k in range(0, len(todo), batch):
        chunk = todo[k:k + batch]
        try: res = find(chunk) or {}
        except Exception as e: log(f"similar lookup failed for a batch: {e}"); continue
        # the lookup sometimes keys answers as "F1 (Movie, 2025)" or with different punctuation: match loosely
        key = lambda x: re.sub(r"[^a-z0-9]", "", re.sub(r"\s*\([^)]*\)\s*$", "", str(x)).lower())
        loose = {key(k): v for k, v in res.items()}
        with lock(cfg, 60):
            wb, ws, col = open_book(cfg)
            for t in chunk:
                v = format_similar(res.get(t["title"]) or loose.get(key(t["title"])))
                if not v: continue
                try: ws.cell(find_row(ws, col, t["title"]), col["Similar"]).value = v; filled += 1
                except KeyError: pass
            wb.save(cfg.sheet)
        log(f"Similar: {min(k + batch, len(todo))}/{len(todo)} looked up, {filled} filled")
    return filled


def apply_weekly(cfg, results, dry=False, everything=False):
    """Apply the weekly check. Only touches streaming + notes, and fills empty detail cells.
    Low-confidence streaming changes are noted, not applied. Returns a one-line summary."""
    today = datetime.date.today().strftime("%-d %b %Y")
    changes, possible, filled = [], [], 0
    with lock(cfg, 300):
        wb, ws, col = open_book(cfg)
        for r in range(2, last_row(ws, col) + 1):
            t = ws.cell(r, col["Title"]).value
            if not t or t not in results or (not everything and str(ws.cell(r, col["Watched"]).value or "").strip().lower() == "yes"): continue
            info, kind = results[t], ws.cell(r, col["Type"]).value or "Movie"
            sv = [x for x in info.get("services", []) if x]
            new = ", ".join(sv) if sv else "Rent/buy only"
            old = ws.cell(r, col[STREAMING]).value or ""
            note = (info.get("note") or "").strip()
            unchanged = set(split(old)) == set(sv) or (not sv and (old == "Rent/buy only" or old.startswith("Not streaming")))
            if old in ("", PENDING, "Not checked yet"):
                ws.cell(r, col[STREAMING]).value = new
            elif not unchanged:
                if info.get("confidence") == "low":
                    possible.append(t)
                    note = (note.rstrip(".") + ". " if note else "") + f"Possible change ({today}): {new}. Unconfirmed, check JustWatch."
                else:
                    gained = [x for x in sv if x not in old]
                    lost = [x for x in split(old) if x not in sv]
                    bits = ([f"now on {', '.join(gained)}"] if gained else []) + ([f"left {', '.join(lost)}"] if lost else [])
                    changes.append(f"{t}: {'; '.join(bits) or 'updated'}")
                    ws.cell(r, col[STREAMING]).value = new
                    note = (note.rstrip(".") + ". " if note else "") + f"Updated {today}, was: {old}."
            ws.cell(r, col["Availability notes"]).value = note or None
            before = [ws.cell(r, col[n]).value for n in NEED_FIELDS.values() if n in col]
            fill(ws, col, r, info, kind, only_empty=True)
            filled += before != [ws.cell(r, col[n]).value for n in NEED_FIELDS.values() if n in col]
        if "Summary" in wb.sheetnames:
            s = wb["Summary"]
            spot = next(((c.row, c.column + 1) for row in s.iter_rows() for c in row if c.value == "Last checked"), None)
            if not spot: s["I8"] = "Last checked"; spot = (8, 10)
            s.cell(*spot).value = today
        if not dry:
            backup(cfg, "update")
            wb.save(cfg.sheet)
    leaving = [t for t, i in results.items() if "leav" in (i.get("note") or "").lower()]
    parts = []
    if changes: parts.append(f"{len(changes)} changed: " + "; ".join(changes))
    if leaving: parts.append("Leaving soon: " + ", ".join(leaving))
    if possible: parts.append(f"{len(possible)} possible changes to check")
    if filled: parts.append(f"details filled in for {filled}")
    return ("DRY RUN. " if dry else "") + (" | ".join(parts) or f"No changes ({len(results)} titles checked)")
