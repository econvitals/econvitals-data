#!/usr/bin/env python3
"""parts/use.py — the data behind “Who is using AI”, a section of the AI Monitor's Overview.

Writes `lab/ai-monitor/use.json`. Until 2026-12-10 these blocks were built by parts/prod.py into
prod.json, for the tab then called “Productivity and use”; Jason moved the section to the Overview
that day and they moved here unchanged: the same fetches, the same numbers, the same block names.
Each source is read from its publisher:

  btos       Census Bureau, Business Trends and Outlook Survey: share of firms using AI in the last
             two weeks, and expecting to in the next six months. TWO SERIES, never spliced: the
             original question ("in producing goods or services", September 2023 to September 2025;
             Census's "AI Core Questions" workbook) and the widened one ("in any of its business
             functions", collection from November 17, 2025; the JSON files behind Census's own
             charts). No key needed: these are files on census.gov/hfp/btos, not the Census API.
  ramp       Ramp AI Index: share of businesses on Ramp's platform with paid AI subscriptions,
             overall and by firm size, read from the data embedded in ramp.com/data/ai-index
             (Ramp's own page; FRED is never read). The page is a web app, so this is the most
             fragile fetch here.
             The index begins in July 2023 on Ramp's page; FRED's copy is dated from January
             2023 with six empty rows. Ramp's four size groups keep Ramp's names, and the note
             under the chart says which FRED names correspond (`RAMP_SIZES`).
             From the same page (added 2026-12-11): AI spend per employee per month among firms
             paying for AI — the median firm, by size group, and the medians of the top 10% and
             top 1% of payers — a measure of how intensively firms use AI (`_ramp_spend`).
  anthropic  Anthropic Economic Index (Hugging Face `Anthropic/EconomicIndex`, CC BY): for the
             latest release, the U.S. and global split of Claude use by use case (work, personal,
             coursework), by automation against augmentation, and by occupation group. The release
             file is about 220 MB, so it is downloaded ONLY when the dataset shows a release folder
             newer than the one the published file was built from (`meta.stamps.anthropic`).
  openai     OpenAI Signals (cdn.openai.com/signals/data-download-csv.zip, CC BY 4.0): the
             work-related share of consumer ChatGPT messages, United States and all countries,
             monthly; and the topics of U.S. messages, quarterly.
  atlas      Google's AI & Economy ATLAS v1.0 (ai.google/economy/atlas, CC BY 4.0; added 2026-12-10): from
             the occupations file in its 42 KB zip, for the United States by major occupation group, the
             share of work interactions that ask for a whole task to be done (`full_automation_pct`) and
             the share that are non-routine cognitive work (`non_routine_cognitive_pct`), with the
             all-countries figures beside them. A first edition, from a sample of use of the Gemini App,
             Google AI Mode and the Gemini API in April 2026; Workspace and enterprise use are not in
             it. Google leaves a cell blank where the sample is too small, and so does this file. Three
             headline figures from the paper are carried as dated text (`ATLAS_DATED`), read in the
             paper itself. The zip's state map and household time-use files are not used.
  dated      Survey figures quoted from named public pages with their dates (the page marks these
             with a diamond): the Real-Time Population Survey tracker, Gallup, Pew. Typed in below
             from the pages as read on the `checked` date; nothing here scrapes them.

NO 2019 VALUE IS EVER INVENTED. The page's benchmark is the end of 2019 (November 2022 as the
option), and none of these series reaches back that far: `benchmark.series` lists each one's first
reading, which is what the page measures it from under either setting, and says so.

A FAILED SOURCE IS CARRIED FORWARD AND SAID SO. Each block is fetched on its own; when one fails
its last published block is kept from the existing output and the failure is written to
`meta.warnings` (the page prints its as-of dates from each block, so a stale block shows its own
date). A source that fails with nothing to carry forward raises — except `atlas` (added later; the
page draws without it), which is then left out with a warning. `build()` returns the object; running
the file writes it.

THE FIRST RUN after the move reads the Anthropic block (and anything it must carry forward) from the
old prod.json when use.json does not exist yet, so the 220 MB release is not downloaded again.

    python builders/ai-monitor/parts/use.py                 # write lab/ai-monitor/use.json here
    python builders/ai-monitor/parts/use.py --site DIR      # also write DIR/lab/ai-monitor/use.json
    AIM_PROD_CACHE=DIR python ... use.py                     # reuse/keep the big Anthropic download in DIR
    python builders/ai-monitor/parts/use.py --force         # re-read the Anthropic release regardless

Standard library plus `requests` only.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import os
import re
import sys
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

import requests

OUT = "lab/ai-monitor/use.json"
OLD = "lab/ai-monitor/prod.json"       # where these blocks lived before 2026-12-10 (first run only)
REPO = Path(__file__).resolve().parents[3]
UA = {"User-Agent": "Econvitals (econvitals.org) feedback@econvitals.org"}
BROWSER = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"}
FORCE = False


def _get(url, headers=UA, timeout=90, stream=False):
    r = requests.get(url, headers=headers, timeout=timeout, stream=stream)
    r.raise_for_status()
    return r


_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
           "October", "November", "December"]


def _month_name(iso):
    """'2023-07-01' → 'July 2023'."""
    return f"{_MONTHS[int(iso[5:7]) - 1]} {iso[:4]}"


def _pct(v):
    """'10.0%' → 10.0; Census's suppression marks ('S', '.', '') → None."""
    if v is None:
        return None
    s = str(v).strip().rstrip("%")
    try:
        return round(float(s), 2)
    except ValueError:
        return None


def _latest(data, cols):
    out = {}
    for c in cols:
        for row in reversed(data):
            if row.get(c) is not None:
                out[c] = {"date": row["date"], "value": row[c]}
                break
    return out


def _chart(slug, title, units, source, source_url, note, series, data, freq, **extra):
    """An object in the shape of the site's chart files, so the one renderer draws it."""
    cols = [s["col"] for s in series]
    c = {"slug": slug, "title": title, "type": "line", "freq": freq, "units": units,
         "source": source, "sourceUrl": source_url, "note": note,
         "series": [dict({"style": "solid", "color": None, "label_at": None}, **s) for s in series],
         "refs": [], "date_col": "date", "columns": cols, "data": data, "latest": _latest(data, cols)}
    c.update(extra)
    return c


# ── a minimal .xlsx reader (standard library) ───────────────────────────────────────────────────
_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
       "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
       "p": "http://schemas.openxmlformats.org/package/2006/relationships"}


def _colnum(ref):
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group(0):
        n = n * 26 + ord(ch) - 64
    return n - 1


def read_xlsx(blob: bytes, want: set) -> dict:
    z = zipfile.ZipFile(io.BytesIO(blob))
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", _NS):
            shared.append("".join(t.text or "" for t in si.iter("{%s}t" % _NS["m"])))
    rels = {r.get("Id"): r.get("Target")
            for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels")).findall("p:Relationship", _NS)}
    out = {}
    for sh in ET.fromstring(z.read("xl/workbook.xml")).find("m:sheets", _NS):
        name = sh.get("name")
        if name not in want:
            continue
        target = rels[sh.get("{%s}id" % _NS["r"])]
        path = target.lstrip("/") if target.startswith("/") else "xl/" + target
        rows = []
        for row in ET.fromstring(z.read(path)).iter("{%s}row" % _NS["m"]):
            vals = []
            for c in row.findall("m:c", _NS):
                i, t, v = _colnum(c.get("r")), c.get("t"), c.find("m:v", _NS)
                if t == "s" and v is not None:
                    val = shared[int(v.text)]
                elif t == "inlineStr":
                    val = "".join(x.text or "" for x in c.iter("{%s}t" % _NS["m"]))
                else:
                    val = v.text if v is not None else None
                while len(vals) <= i:
                    vals.append(None)
                vals[i] = val
            if any(x not in (None, "") for x in vals):
                rows.append(vals)
        out[name] = rows
    missing = want - set(out)
    if missing:
        raise RuntimeError(f"workbook is missing sheets: {sorted(missing)}")
    return out


# ── Census BTOS ─────────────────────────────────────────────────────────────────────────────────
BTOS = "https://www.census.gov/hfp/btos"
BTOS_PAGE = "https://www.census.gov/hfp/btos/data"
BTOS_OLD_XLSX = BTOS + "/downloads/AI%20Core%20Questions.xlsx"
BTOS_WORDING = BTOS + "/downloads/AI%20Question%20Wording%20Updates.pdf"
BREAK = "2025-11-17"   # first collection day under the widened question (Census note, 2025-12-03)
NOW_Q, NEXT_Q = "Current AI Use (Last Two Weeks)", "Expected AI Use (Next Six Months)"
SIZES = [("A", "1-4 Employees", "1–4 employees"), ("B", "5-9 Employees", "5–9 employees"),
         ("C", "10-19 Employees", "10–19 employees"), ("D", "20-49 Employees", "20–49 employees"),
         ("E", "50-99 Employees", "50–99 employees"), ("F", "100-249 Employees", "100–249 employees"),
         ("G", "250+ Employees", "250 or more employees")]
SECTORS = [("51", "Information", "Information"),
           ("54", "Professional, Scientific, and Technical Services", "Professional, scientific and technical services"),
           ("52", "Finance and Insurance", "Finance and insurance"),
           ("61", "Educational Services", "Educational services"),
           ("31", "Manufacturing", "Manufacturing"),
           ("44", "Retail Trade", "Retail trade")]
BTOS_SOURCE = "U.S. Census Bureau, Business Trends and Outlook Survey."


def _mdy(s):
    m, d, y = s.split("/")
    return f"{y}-{int(m):02d}-{int(d):02d}"


def build_btos() -> dict:
    wb = read_xlsx(_get(BTOS_OLD_XLSX).content,
                   {"National Estimates", "Sector Estimates", "Employment Size Estimates",
                    "Collection and Reference Dates"})
    col_end = {r[0]: _mdy(r[2]) for r in wb["Collection and Reference Dates"][1:] if r[0] and r[0].isdigit()}

    def old_rows(sheet, lead):
        """{(group, 'now'|'next'): {date: pct}} for the 'Yes' answers of the original question."""
        rows = wb[sheet]
        head = rows[0]
        out = {}
        for r in rows[1:]:
            if len(r) < lead + 5 or (r[lead + 3] or "").strip() != "Yes":
                continue
            q = r[lead + 1] or ""
            which = "now" if q.startswith("In the last two weeks") else "next" if q.startswith("During the next six months") else None
            if not which or "Artificial Intelligence" not in q:
                continue
            ser = {}
            for h, v in zip(head[lead + 4:], r[lead + 4:]):
                if h in col_end and _pct(v) is not None:
                    ser[col_end[h]] = _pct(v)
            out[(r[0] if lead else "all", which)] = ser
        return out

    o_nat = old_rows("National Estimates", 0)
    o_sec = old_rows("Sector Estimates", 1)
    o_siz = old_rows("Employment Size Estimates", 1)
    if len(o_nat.get(("all", "now"), {})) < 40:
        raise RuntimeError("BTOS original-question series came back short")

    nat = _get(BTOS + "/ai_national.json").json()
    sec = _get(BTOS + "/AI_sector.json").json()
    siz = _get(BTOS + "/AI_empsize.json").json()
    n_now = {r["Date"]: float(r["Estimate"]) for r in nat if r["xmltag"] == NOW_Q}
    n_next = {r["Date"]: float(r["Estimate"]) for r in nat if r["xmltag"] == NEXT_Q}
    if not n_now or min(n_now) < "2025-11-17":
        raise RuntimeError("BTOS new-question series does not start where the wording changed")

    dates = sorted(set(o_nat[("all", "now")]) | set(n_now))
    data = [{"date": d,
             "old": o_nat[("all", "now")].get(d), "new": n_now.get(d),
             "old_next": o_nat.get(("all", "next"), {}).get(d), "new_next": n_next.get(d)} for d in dates]
    note = ("Share of firms answering yes, every two weeks, dated by the last day of collection. "
            "From November 17, 2025 the Census Bureau widened the question from AI use “in producing "
            "goods or services” to use “in any of its business functions” and started a new series; "
            "the two are not comparable and are drawn separately. No survey was collected from "
            "October 6 to November 16, 2025, during the lapse in federal funding.")
    national = _chart(
        "aim-btos-ai-use", "Firms Using AI, Census Business Survey", "Percent of firms",
        BTOS_SOURCE, BTOS_PAGE, note,
        [{"col": "old", "label": "Used AI in the last two weeks: original question"},
         {"col": "new", "label": "Used AI in the last two weeks: widened question"},
         {"col": "old_next", "label": "Expect to use AI in the next six months: original question", "style": "dashed"},
         {"col": "new_next", "label": "Expect to use AI in the next six months: widened question", "style": "dashed"}],
        data, "biweekly", vrefs=[{"x": BREAK}])

    def group_view(slug, title, groups, new_rows, key, old):
        new = {}
        for r in new_rows:
            if r["xmltag"] == NOW_Q:
                new.setdefault(r[key], {})[r["Date"]] = float(r["Estimate"])
        ds = sorted({d for g in new.values() for d in g})
        series, rows, table = [], [{"date": d} for d in ds], []
        for i, (code, census_name, label) in enumerate(groups):
            if census_name not in new:
                raise RuntimeError(f"BTOS: no rows for {census_name}")
            col = f"g{i}"
            series.append({"col": col, "label": label})
            for row in rows:
                row[col] = new[census_name].get(row["date"])
            o = old.get((code, "now"), {})
            od, nd = (max(o) if o else None), sorted(new[census_name])
            table.append({"group": label,
                          "old_first": o.get(min(o)) if o else None, "old_first_date": min(o) if o else None,
                          "old_last": o.get(od) if o else None, "old_last_date": od,
                          "new_first": new[census_name][nd[0]], "new_first_date": nd[0],
                          "latest": new[census_name][nd[-1]], "latest_date": nd[-1]})
        ch = _chart(slug, title, "Percent of firms", BTOS_SOURCE, BTOS_PAGE,
                    "Share of firms that used AI in any business function in the last two weeks: the widened "
                    "question, asked since November 17, 2025. Readings under the original, narrower question "
                    "are in the table below and are not comparable.", series, rows, "biweekly")
        return {"chart": ch, "table": table}

    o = o_nat[("all", "now")]
    od, nd = max(o), sorted(n_now)
    return {
        "asof": nd[-1], "break": BREAK, "page": BTOS_PAGE, "wording_note": BTOS_WORDING,
        "old_question": "In the last two weeks, did this business use Artificial Intelligence (AI) in producing goods or services?",
        "new_question": "In the last two weeks, did this business use Artificial Intelligence (AI) in any of its business functions?",
        "national": {"chart": national,
                     "table": [{"group": "All firms", "old_first": o[min(o)], "old_first_date": min(o),
                                "old_last": o[od], "old_last_date": od,
                                "new_first": n_now[nd[0]], "new_first_date": nd[0],
                                "latest": n_now[nd[-1]], "latest_date": nd[-1]}],
                     "expect_latest": n_next.get(nd[-1])},
        "size": group_view("aim-btos-ai-use-size", "Firms Using AI, by Number of Employees", SIZES, siz, "EMPSIZE", o_siz),
        "sector": group_view("aim-btos-ai-use-sector", "Firms Using AI, Selected Sectors", SECTORS, sec, "NAICS", o_sec),
    }


# ── Ramp AI Index ───────────────────────────────────────────────────────────────────────────────
RAMP_PAGE = "https://ramp.com/data/ai-index"
# Ramp's own four size groups, in Ramp's order, with the plain label this page prints. FRED carries
# three of them under other names (checked value by value on 2026-12-09): its "Small Businesses"
# (RAMPAISMB) is Ramp's Micro-SMB, its "Medium-Sized Businesses" (RAMPAIMIDMARKET) is Ramp's SMB and
# its "Large Businesses" (RAMPAIENTERPRISE) is Ramp's Mid-Market; Ramp's Enterprise group is not on
# FRED. The fourth field is FRED's name for the same series, for the note a reader sees.
RAMP_SIZES = [("1. Micro-SMB (MIC)", "micro", "Micro businesses", "Small Businesses"),
              ("2. SMB", "small", "Small businesses", "Medium-Sized Businesses"),
              ("3. Mid-Market (MM)", "mid", "Mid-market businesses", "Large Businesses"),
              ("4. Enterprise (ENT)", "ent", "Enterprise businesses", None)]
# Ramp's page carries the index from July 2023. FRED dates its copy from January 2023, but its rows
# for January to June 2023 are empty (read 2026-12-09), so there is no first half of 2023 to add.
# If Ramp's page ever starts earlier, the series here starts earlier by itself.


def build_ramp() -> dict:
    html = _get(RAMP_PAGE, headers=BROWSER).text
    chunks = re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>', html, flags=re.S)
    flat = "".join(json.loads('"' + c + '"') for c in chunks)
    dec = json.JSONDecoder()

    def block(name):
        i = flat.find('"%s":' % name)
        if i < 0:
            raise RuntimeError(f"Ramp page no longer carries {name}")
        return dec.raw_decode(flat, i + len(name) + 3)[0]

    overall = {r["date_month"]: round(float(r["adoption_rate_pct"]), 2) for r in block("adoptionOverall")}
    by_size = {}
    for r in block("adoptionSize"):
        by_size.setdefault(r["business_size"], {})[r["date_month"]] = round(float(r["adoption_rate_pct"]), 2)
    if len(overall) < 24 or not all(g[0] in by_size for g in RAMP_SIZES):
        raise RuntimeError("Ramp series came back short or with new size classes")
    if not all(0 < v < 100 for v in overall.values()):
        raise RuntimeError("Ramp adoption rate out of range")
    dates = sorted(overall)
    data = []
    for d in dates:
        row = {"date": d, "all": overall[d]}
        for k, col, _, _ in RAMP_SIZES:
            row[col] = by_size[k].get(d)
        data.append(row)
    first = dates[0]
    fred = [(l, f) for _, _, l, f in RAMP_SIZES if f]
    not_fred = [l for _, _, l, f in RAMP_SIZES if not f]
    ch = _chart(
        "aim-ramp-ai-index", "Businesses Paying for AI, Ramp AI Index", "Percent of businesses on Ramp",
        "Ramp AI Index.", RAMP_PAGE,
        "Share of U.S. businesses using Ramp’s corporate cards and bill payment that paid for an AI model, "
        "platform or tool in the month. Ramp’s customers are not a representative sample of U.S. firms, and "
        "the measure counts paid subscriptions and contracts only, not free tools or employees’ own accounts. "
        f"The index has no reading before {_month_name(first)}, its first month. "
        "The four size groups are Ramp’s own: micro, small, mid-market and enterprise. "
        "FRED’s copy of the index names three of them differently: "
        + ", ".join(f"its “{f}” is Ramp’s {l.split()[0].lower()} group" for l, f in fred[:-1])
        + f" and its “{fred[-1][1]}” is Ramp’s {fred[-1][0].split()[0].lower()} group; "
        + f"Ramp’s {not_fred[0].split()[0].lower()} group is not on FRED. "
        "FRED’s chart is dated from January 2023, but it holds no values before "
        f"{_month_name(first)} either.",
        [{"col": "all", "label": "All businesses"}] + [{"col": c, "label": l} for _, c, l, _ in RAMP_SIZES],
        data, "monthly")
    prev12 = overall.get(f"{int(dates[-1][:4]) - 1}{dates[-1][4:]}")
    return {"asof": dates[-1], "page": RAMP_PAGE, "chart": ch, "latest": overall[dates[-1]],
            "change_12m": round(overall[dates[-1]] - prev12, 2) if prev12 is not None else None,
            "first": {"date": first, "value": overall[first]},
            "change_since_first": round(overall[dates[-1]] - overall[first], 2),
            "sizes": [{"col": c, "label": l, "ramp_name": k, "fred_name": f} for k, c, l, f in RAMP_SIZES],
            "spend": _ramp_spend(block)}


def _ramp_spend(block) -> dict:
    """Ramp's AI spend per employee: monthly AI spending divided by employee count, among the firms
    paying for AI only (so it measures how intensively payers use AI, not how many firms pay). Added
    2026-12-11 on the recommendation of someone at Ramp, as a measure of AI intensity. Ramp publishes
    the median firm, the median within its top 10% and top 1% of payers, and the median by three of its
    four size groups (no enterprise group for this measure)."""
    rows = {r["date_month"]: r for r in block("spendPerEmployee")}
    by_size = {}
    for r in block("spendPerEmployeeCurated"):
        if r.get("dimension_type") == "fte_segment" and isinstance(r.get("median_pepm"), (int, float)):
            by_size.setdefault(r["dimension_value"], {})[r["date_month"]] = round(float(r["median_pepm"]), 2)
    sizes = [(k, c, l) for k, c, l, _ in RAMP_SIZES if k in by_size]
    dates = sorted(d for d, r in rows.items() if isinstance(r.get("median_pepm"), (int, float)))
    if len(dates) < 24 or len(sizes) < 3:
        raise RuntimeError("Ramp spend per employee came back short or without its size groups")
    med = {d: round(float(rows[d]["median_pepm"]), 2) for d in dates}
    if not all(0 < v < 1000 for v in med.values()):
        raise RuntimeError("Ramp median spend per employee out of range")
    data = [dict({"date": d, "all": med[d]}, **{c: by_size[k].get(d) for k, c, _ in sizes}) for d in dates]
    last, first = dates[-1], dates[0]
    prev12 = med.get(f"{int(last[:4]) - 1}{last[4:]}")
    top = lambda key: (round(float(rows[last][key]), 2)
                       if isinstance(rows[last].get(key), (int, float)) else None)
    ch = _chart(
        "aim-ramp-ai-spend-per-employee", "AI Spending per Employee, Firms Paying for AI",
        "Dollars per employee per month, median firm",
        "Ramp AI Index.", RAMP_PAGE,
        "Monthly spending on AI models, subscriptions, tokens and APIs through Ramp’s corporate cards and "
        "bill payment, divided by the firm’s employee count, for the median firm among those paying for AI "
        "that month. Firms not paying for AI are left out, so the measure shows how much payers spend, not "
        "how many firms pay. Current dollars, not adjusted for inflation or for changes in AI prices. "
        f"The series has no reading before {_month_name(first)}, its first month. The size groups are "
        "Ramp’s own; Ramp does not publish this measure for its enterprise group.",
        [{"col": "all", "label": "All firms paying for AI"}] + [{"col": c, "label": l} for _, c, l in sizes],
        data, "monthly")
    return {"asof": last, "chart": ch, "latest": med[last],
            "year_ago": prev12, "ratio_12m": round(med[last] / prev12, 2) if prev12 else None,
            "first": {"date": first, "value": med[first]},
            "top10": top("top_10_percent_median_pepm"), "top1": top("top_1_percent_median_pepm")}


# ── Anthropic Economic Index ────────────────────────────────────────────────────────────────────
HF_API = "https://huggingface.co/api/datasets/Anthropic/EconomicIndex/tree/main"
HF_FILE = "https://huggingface.co/datasets/Anthropic/EconomicIndex/resolve/main/"
HF_PAGE = "https://huggingface.co/datasets/Anthropic/EconomicIndex"
AEI_HUB = "https://www.anthropic.com/economic-index"
AEI_METRICS = {"use_case_work_pct": "work", "use_case_personal_pct": "personal",
               "use_case_coursework_pct": "coursework",
               "collaboration_bucket_automation_pct": "automation",
               "collaboration_bucket_augmentation_pct": "augmentation",
               "usage_pct": "usage_share", "usage_per_capita_index": "per_capita_index"}


def build_anthropic(prev: dict | None) -> dict:
    tree = _get(HF_API).json()
    releases = sorted(x["path"] for x in tree if x["type"] == "directory" and re.fullmatch(r"release_\d{4}_\d{2}_\d{2}", x["path"]))
    if not releases:
        raise RuntimeError("no release folders in Anthropic/EconomicIndex")
    rel = releases[-1]
    if prev and prev.get("release") == rel and not FORCE:
        return prev                                   # nothing new: no download
    files = _get(f"{HF_API}/{rel}/data").json()
    cands = [x["path"] for x in files if re.search(r"/aei_claude_ai_[\d-]+\.csv$", x["path"])]
    if not cands:
        raise RuntimeError(f"{rel}: no aei_claude_ai_<date>.csv (the release layout changed)")
    path = cands[0]
    cache = os.environ.get("AIM_PROD_CACHE")
    local = Path(cache) / Path(path).name if cache else None
    if local and local.exists():
        lines = open(local, newline="", encoding="utf-8")
    else:
        r = _get(HF_FILE + path, timeout=900, stream=True)
        if local:
            with open(local, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
            lines = open(local, newline="", encoding="utf-8")
        else:
            r.encoding = "utf-8"
            lines = r.iter_lines(decode_unicode=True)
    keep = {}        # (month, geo) → {"overall": {...}, "occ": {name: pct}}
    for row in csv.DictReader(lines):
        geo = row["geo_id"]
        if geo not in ("USA", "GLOBAL"):
            continue
        slot = keep.setdefault((row["date_start"], geo), {"overall": {}, "occ": {}})
        if row["category_name"] == "overall" and row["metric_id"] in AEI_METRICS:
            slot["overall"][AEI_METRICS[row["metric_id"]]] = float(row["value"])
        elif (row["category_name"] == "soc_occupation" and row["hierarchy_level"] == "1"
              and row["metric_id"] == "pct"):
            slot["occ"][row["node_name"]] = float(row["value"])
    months = sorted({m for m, _ in keep})
    if not months:
        raise RuntimeError(f"{rel}: no U.S. or global rows found")
    m = months[-1]
    us, gl = keep.get((m, "USA")), keep.get((m, "GLOBAL"))
    need = {"work", "personal", "coursework", "automation", "augmentation"}
    if not us or not gl or not need <= set(us["overall"]) or len(us["occ"]) < 15:
        raise RuntimeError(f"{rel}: the U.S. cuts are incomplete")
    occ = [{"group": k, "us": v, "global": gl["occ"].get(k)} for k, v in sorted(us["occ"].items(), key=lambda kv: -kv[1])]
    return {"release": rel, "release_date": rel[8:].replace("_", "-"), "month": m, "months": months,
            "page": AEI_HUB, "data_page": HF_PAGE, "file": path,
            "us": us["overall"], "global": gl["overall"], "occupations": occ}


# ── OpenAI Signals ──────────────────────────────────────────────────────────────────────────────
OAI_ZIP = "https://cdn.openai.com/signals/data-download-csv.zip"
OAI_PAGE = "https://openai.com/signals/data/"


def build_openai() -> dict:
    z = zipfile.ZipFile(io.BytesIO(_get(OAI_ZIP, headers=BROWSER, timeout=180).content))

    def table(name):
        hits = [n for n in z.namelist() if n.endswith("/" + name) or n == name]
        if not hits:
            raise RuntimeError(f"OpenAI Signals: {name} is no longer in the download")
        return list(csv.DictReader(io.StringIO(z.read(hits[0]).decode("utf-8-sig"))))

    us = {r["month"]: float(r["share_of_messages"]) * 100 for r in table("share_of_messages_by_work_related_country_month.csv")
          if r["country"] == "US" and r["work_related"] == "1"}
    world = {r["month"]: float(r["share_of_messages"]) * 100 for r in table("share_of_messages_by_work_related_month.csv")
             if r["work_related"] == "1"}
    if len(us) < 12:
        raise RuntimeError("OpenAI Signals: U.S. work-related series came back short")
    dates = sorted(set(us) | set(world))
    data = [{"date": d, "us": round(us[d], 1) if d in us else None,
             "world": round(world[d], 1) if d in world else None} for d in dates]
    ch = _chart(
        "aim-openai-work-share", "Share of ChatGPT Messages That Are Work-Related", "Percent of messages",
        "OpenAI Signals (CC BY 4.0).", OAI_PAGE,
        "Consumer ChatGPT plans only, adults, from a sample of one million messages a month classified by "
        "software, with statistical noise added to protect privacy. Business and enterprise plans are "
        "excluded, so the figures understate use at work.",
        [{"col": "us", "label": "United States"}, {"col": "world", "label": "All countries"}], data, "monthly")
    tq = [r for r in table("usa_share_of_messages_by_topic_quarter.csv") if r["country"] == "US"]
    quarters = sorted({r["quarter"] for r in tq})
    first, last = quarters[0], quarters[-1]
    f = {r["topic"]: float(r["share_of_messages"]) * 100 for r in tq if r["quarter"] == first}
    topics = [{"topic": r["topic"], "share": round(float(r["share_of_messages"]) * 100, 1),
               "share_first": round(f[r["topic"]], 1) if r["topic"] in f else None}
              for r in tq if r["quarter"] == last]
    topics.sort(key=lambda t: -t["share"])
    first_us = min(us)
    ch["note"] += f" The series has no reading before {_month_name(first_us)}, the first month OpenAI publishes."
    return {"asof": dates[-1], "page": OAI_PAGE, "chart": ch,
            "first": {"date": first_us, "value": round(us[first_us], 1)},
            "topics": {"quarter": last, "first_quarter": first, "rows": topics}}


# ── Google's AI & Economy ATLAS ─────────────────────────────────────────────────────────────────
ATLAS_ZIP = "https://ai.google/economy/atlas/embed-report-2026/atlas2026/data/atlas_v1_public_data.zip"
ATLAS_PAGE = "https://ai.google/economy/atlas/"
ATLAS_PAPER = "https://ai.google/static/documents/GoogleATLASv1.pdf"
ATLAS_ARXIV = "https://arxiv.org/abs/2608.00038"
ATLAS_FILE = "atlas_v1_work_occupations.csv"
# The 22 major groups of the 2018 Standard Occupational Classification (BLS), named as the Anthropic block names them.
SOC_MAJOR = {
    "11": "Management", "13": "Business and Financial Operations", "15": "Computer and Mathematical",
    "17": "Architecture and Engineering", "19": "Life, Physical, and Social Science", "21": "Community and Social Service",
    "23": "Legal", "25": "Educational Instruction and Library", "27": "Arts, Design, Entertainment, Sports, and Media",
    "29": "Healthcare Practitioners and Technical", "31": "Healthcare Support", "33": "Protective Service",
    "35": "Food Preparation and Serving Related", "37": "Building and Grounds Cleaning and Maintenance",
    "39": "Personal Care and Service", "41": "Sales and Related", "43": "Office and Administrative Support",
    "45": "Farming, Fishing, and Forestry", "47": "Construction and Extraction", "49": "Installation, Maintenance, and Repair",
    "51": "Production", "53": "Transportation and Material Moving",
}
# Headline figures (◇), each read in the paper's executive summary and Section 3 on `checked`. The numbers are
# the paper's own; the first is for U.S. employment, the other two are measured across all countries.
ATLAS_DATED = {
    "checked": "2026-12-10",
    "items": [
        {"id": "atlas-employment", "text": "Share of total U.S. employment in the occupations where Google observed AI use", "value": "just above 88%",
         "source": "Google, AI & Economy ATLAS v1.0", "url": ATLAS_PAPER, "date": "2026-07-23",
         "note": "Those occupations are over 68% of all detailed occupations, counted across all countries."},
        {"id": "atlas-tasks", "text": "Share of an occupation’s tasks for which AI is used, in the median occupation with any AI use", "value": "21%",
         "source": "Google, AI & Economy ATLAS v1.0", "url": ATLAS_PAPER, "date": "2026-07-23",
         "note": "Measured across all countries, not for the United States alone."},
        {"id": "atlas-automation", "text": "Share of AI conversations in non-routine cognitive work that try to automate a task end to end", "value": "less than 10%",
         "source": "Google, AI & Economy ATLAS v1.0", "url": ATLAS_PAPER, "date": "2026-07-23",
         "note": "For routine cognitive work the paper puts it at more than a quarter."},
    ],
}


def build_atlas() -> dict:
    blob = _get(ATLAS_ZIP, headers=BROWSER, timeout=120).content
    z = zipfile.ZipFile(io.BytesIO(blob))
    if ATLAS_FILE not in z.namelist():
        raise RuntimeError(f"the ATLAS zip has no {ATLAS_FILE} (it holds {z.namelist()})")
    rows = list(csv.DictReader(io.StringIO(z.read(ATLAS_FILE).decode("utf-8-sig"))))
    need = {"geographic_region", "soc_code", "full_automation_pct", "non_routine_cognitive_pct"}
    if not rows or not need <= set(rows[0]):
        raise RuntimeError(f"{ATLAS_FILE}: columns changed ({sorted(rows[0]) if rows else 'no rows'})")

    def num(v):
        try:
            return round(float(v), 2)
        except (TypeError, ValueError):
            return None                               # a blank cell: suppressed by Google for too little data

    major = {(r["geographic_region"].strip(), r["soc_code"].strip()[:2]): r for r in rows if r["soc_code"].strip().endswith("-0000")}
    groups = []
    for code, name in SOC_MAJOR.items():
        us, gl = major.get(("US", code)), major.get(("GLOBAL", code))
        if not us:
            continue
        groups.append({"soc": f"{code}-0000", "group": name,
                       "full_automation": num(us["full_automation_pct"]), "non_routine_cognitive": num(us["non_routine_cognitive_pct"]),
                       "global_full_automation": num(gl["full_automation_pct"]) if gl else None,
                       "global_non_routine_cognitive": num(gl["non_routine_cognitive_pct"]) if gl else None})
    if len(groups) < 20 or sum(g["full_automation"] is not None for g in groups) < 12:
        raise RuntimeError(f"{ATLAS_FILE}: only {len(groups)} U.S. major occupation groups, or too few with a figure")
    bad = [g["soc"] for g in groups for k in ("full_automation", "non_routine_cognitive") if g[k] is not None and not 0 <= g[k] <= 100]
    if bad:
        raise RuntimeError(f"{ATLAS_FILE}: a share outside 0–100 for {bad}")
    stamp = z.getinfo(ATLAS_FILE).date_time
    return {"version": "v1.0", "credit": "Google, AI & Economy ATLAS v1.0", "license": "CC BY 4.0",
            "page": ATLAS_PAGE, "paper": ATLAS_PAPER, "arxiv": ATLAS_ARXIV, "data": ATLAS_ZIP, "paper_date": "2026-07-23",
            "sample": "2026-04-01", "file_date": f"{stamp[0]}-{stamp[1]:02d}-{stamp[2]:02d}",
            "surfaces": ["Gemini App", "Google AI Mode", "Gemini API"],
            "groups": groups, "not_published": [g["soc"] for g in groups if g["full_automation"] is None],
            "dated": ATLAS_DATED}


# ── dated text (◇): quoted from the named page, as read on `checked` ────────────────────────────
DATED = {
    "checked": "2026-12-08",
    "items": [
        {"id": "rps-any", "text": "Share of U.S. adults ages 18 to 64 who used generative AI, at work or at home", "value": "60.8%",
         "source": "Real-Time Population Survey, GenAI Adoption Tracker (Bick, Blandin, Deming and McKittrick)",
         "url": "https://www.genaiadoptiontracker.com/", "date": "August 2026 survey"},
        {"id": "rps-work", "text": "Share of employed respondents who used generative AI for work", "value": "40.5%",
         "source": "Real-Time Population Survey, GenAI Adoption Tracker",
         "url": "https://www.genaiadoptiontracker.com/", "date": "August 2026 survey"},
        {"id": "rps-hours", "text": "Share of all work hours spent using generative AI", "value": "5.3%",
         "source": "Real-Time Population Survey, GenAI Adoption Tracker",
         "url": "https://www.genaiadoptiontracker.com/", "date": "August 2026 survey",
         "note": "The same survey put the time saved at 2.1% of all work hours."},
        {"id": "gallup-freq", "text": "Share of U.S. employees who used AI at work a few times a week or more", "value": "32%",
         "source": "Gallup, “How AI Is Changing the Way Employees Spend Time at Work”",
         "url": "https://www.gallup.com/workplace/716585/ai-changing-employees-spend-time-work.aspx", "date": "2026-11-16",
         "note": "Survey of August 5–19, 2026. In the same survey 16% used AI daily and 53% at least a few times a year."},
        {"id": "pew-chatbots", "text": "Share of U.S. adults who said they ever use AI chatbots such as ChatGPT, Gemini or Copilot", "value": "49%",
         "source": "Pew Research Center, “Why Don’t Some People Use Chatbots?”",
         "url": "https://www.pewresearch.org/short-reads/2026/10/09/why-dont-some-people-use-chatbots/", "date": "2026-10-09",
         "note": "Survey of February 17–23, 2026; 51% said they never use one."},
    ],
}


def build() -> dict:
    prev = {}
    for p in (REPO / OUT, REPO / OLD):
        if p.exists():
            try:
                prev = json.loads(p.read_text(encoding="utf-8"))
            except ValueError:
                prev = {}
            if prev.get("anthropic"):
                break
    warnings, out = [], {}
    parts = [("btos", build_btos), ("ramp", build_ramp),
             ("anthropic", lambda: build_anthropic(prev.get("anthropic"))), ("openai", build_openai),
             ("atlas", build_atlas)]
    optional = {"atlas"}                             # the page draws without it: never a reason to fail the file
    for name, fn in parts:
        try:
            out[name] = fn()
        except Exception as e:                      # carry the last published block forward, and say so
            if name not in prev and name in optional:
                warnings.append(f"{name}: not built ({type(e).__name__}: {e}) and nothing published to carry forward")
                continue
            if name not in prev:
                raise RuntimeError(f"{name}: {e} (and nothing published to carry forward)") from e
            out[name] = prev[name]
            warnings.append(f"{name}: not refreshed ({type(e).__name__}: {e}); showing the block published earlier")
    out["dated"] = DATED
    # None of these sources reaches back to the end of 2019 (the page's benchmark) or to November 2022
    # for its current measure, so each is measured from its own first reading; the page prints these
    # dates and never a 2019 value.
    nat = out["btos"]["national"]["table"][0]
    out["benchmark"] = {
        "rule": "first reading",
        "series": [
            {"id": "btos", "name": "Census Bureau, firms using AI (widened question)", "first": nat["new_first_date"],
             "earlier": {"name": "original question", "first": nat["old_first_date"], "last": nat["old_last_date"]}},
            {"id": "ramp", "name": "Ramp AI Index", "first": out["ramp"].get("first", {}).get("date")
                or out["ramp"]["chart"]["data"][0]["date"]},
            {"id": "openai", "name": "OpenAI Signals, work-related share", "first": out["openai"].get("first", {}).get("date")
                or next(r["date"] for r in out["openai"]["chart"]["data"] if r.get("us") is not None)},
            {"id": "anthropic", "name": "Anthropic Economic Index", "first": None,
             "note": "one month, " + out["anthropic"]["month"] + "; shown as a level, never a change"},
        ],
    }
    out["meta"] = {
        "built": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "warnings": warnings,
        "asof": {"btos": out["btos"]["asof"], "ramp": out["ramp"]["asof"],
                 "anthropic": out["anthropic"]["month"], "openai": out["openai"]["asof"],
                 "dated": DATED["checked"],
                 **({"atlas": out["atlas"]["sample"]} if "atlas" in out else {})},
        "stamps": {"anthropic": out["anthropic"]["release"]},
    }
    return out


def main(argv):
    global FORCE
    FORCE = "--force" in argv
    obj = build()
    prev_path = REPO / OUT
    text = json.dumps(obj, ensure_ascii=False, indent=1) + "\n"
    if prev_path.exists():                           # commit only on change: `built` alone is not a change
        try:
            old = json.loads(prev_path.read_text(encoding="utf-8"))
            if {k: v for k, v in old.items() if k != "meta"} == {k: v for k, v in obj.items() if k != "meta"} \
                    and old.get("meta", {}).get("warnings") == obj["meta"]["warnings"]:
                print("use: nothing new")
                text = None
        except ValueError:
            pass
    targets = [prev_path]
    if "--site" in argv:
        targets.append(Path(argv[argv.index("--site") + 1]) / OUT)
    for t in targets:
        if text is None and t.exists():
            continue
        t.parent.mkdir(parents=True, exist_ok=True)
        t.write_text(text if text is not None else prev_path.read_text(encoding="utf-8"), encoding="utf-8")
        print("wrote", t)
    for w in obj["meta"]["warnings"]:
        print("WARNING", w, file=sys.stderr)
    return 1 if obj["meta"]["warnings"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
