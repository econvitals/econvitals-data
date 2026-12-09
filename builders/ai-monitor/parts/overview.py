#!/usr/bin/env python3
"""AI Monitor — the Overview tab's data: the "where AI shows up" board.

    OUT = "lab/ai-monitor/overview.json"
    build() -> dict          (raises when a row cannot be built and there is no earlier file to carry)

    python builders/ai-monitor/parts/overview.py            # build and write OUT in this repo
    python builders/ai-monitor/parts/overview.py --print    # build, print a summary, write nothing
    python builders/ai-monitor/parts/overview.py --also /path/to/site/lab/ai-monitor/overview.json

One row for each link in the chain from the technology to the economy. EVERY row is read by the
same rule (RULES below, shown under the board): the latest published reading, its change since a
base, and the share of the row's own readings since January 1990 (or since the series began, if
later) that were at or below the latest one. BOTH bases are in the file (`bases` on every row), so
the page's switch needs no rebuild: "2019" (the default) is the average of the row's readings in
calendar 2019, "2022" is November 2022 (the fourth quarter of 2022 for a quarterly row). A row
whose record begins after 2019 is measured from its first reading under either base and says so.
There is no overall score and nothing here
is hand-entered: every number is a fetch from the publisher or one of this repo's chart files
(`data/<slug>.json`, kept current by the chartbook's own jobs).

Where each row comes from
    use            Census BTOS, National.xlsx (keyless download)
    investment     BEA NIPA Table 5.3.5 over Table 1.1.5 (BEA API; needs BEA_API_KEY)
    data centers   chart file office-data-center-construction (Census C30) over BEA GDP
    imports        chart file data-center-imports-monthly (Census/BEA) over BEA GDP
    stocks         the Federal Reserve's current Z.1 release (its zip of CSVs, table F51_1_s) over BEA GDP
    seven firms    lab/ai-monitor/markets.json `seven.daily` (the daily share from January 2019) and
                   `seven.bases` (its 2019 average and November 30, 2022 reading, so the board and the
                   Markets tab print the same starting figures); left out if the Markets part has not built them
    electricity    BLS CPI flat files (download.bls.gov; never api.bls.gov)
    productivity   BLS productivity flat file (download.bls.gov)
    unemployment   chart files unemployment-rate-10yr-ma (history) + unemployment-rate (latest)
    jobs vs trend  tools/trend-gaps/industries.json (this repo; the Industries data file), by the
                   arithmetic of the site's tools/trend-gaps/industries-engine.js — checked on every build
    survey rows    lab/ai-monitor/jobs.json `charts.recent_grad_gap` and `charts.share_losing`, if the Jobs part has built it

A source that fails tonight: the row is carried forward from the file already published and
`meta.warnings` says so; with no earlier file the build raises. Standard library only.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
OUT = "lab/ai-monitor/overview.json"

UA = "Econvitals (econvitals.org) feedback@econvitals.org"
BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/126 Safari/537.36")
RECORD_START = "1990-01-01"
REF = "2022-11-01"                    # ChatGPT was released on November 30, 2022
REF_LABEL = "November 2022"

# when a change is ranked against the row's own past changes: the record must hold at least MIN_CHANGES
# of them AND be long enough to hold MIN_APART stretches of that length end to end, without overlap
# (a stretch runs from the first reading of the base to the latest reading). Changes one reading apart
# overlap almost entirely, so 45 of them in an 11-year record are fewer than two separate episodes.
MIN_CHANGES = 12
MIN_APART = 3
_WORDS = ["zero", "one", "two", "three", "four", "five", "six"]
# printed after the page's sentence that those changes overlap one another (meta.bases[base].rule_short)
_SHORT = (f"For that reason a change is ranked only when the row’s record holds at least {MIN_CHANGES} such changes and is "
          f"long enough to hold {_WORDS[MIN_APART]} stretches of that length end to end, without overlap; otherwise the cell "
          "reads “record too short to compare”.")

BASES = ("2019", "2022")              # the page's switch: the 2019 average (default) | November 2022
BASE_YEAR = "2019"

_RECORD = ("and where the latest reading stands in the row’s own record — the share of its readings "
           "since January 1990, or since the series began, that were at or below it.")
RULES = {
    "2019": dict(
        label="the 2019 average", what="the average of calendar 2019",
        rule=("Every row is read the same way: the latest published reading; its change since 2019, "
              "measured from the average of the row’s readings in calendar 2019 (twelve months, four "
              "quarters or, for the seven companies’ daily series, every trading day; for a survey measure that is already a 12-month average, its reading for "
              "December 2019; for a series that began after 2019, its first reading); " + _RECORD),
        rule_ref=("When the shading ranks the change instead, it is the share of all changes in the row’s "
                  "record measured the same way — from a year’s average to the reading as many months or "
                  "quarters after that year’s end as the latest reading is after the end of 2019 — that "
                  "were at or below the change since 2019."), rule_short=_SHORT),
    "2022": dict(
        label=REF_LABEL, what="the month ChatGPT was released",
        rule=("Every row is read the same way: the latest published reading; its change since "
              "November 2022, the month ChatGPT was released (for a quarterly series, the fourth quarter "
              "of 2022; for the seven companies’ daily series, November 30, 2022; for a series that began later, since its first reading); " + _RECORD),
        rule_ref=("When the shading ranks the change instead, it is the share of all changes over the same "
                  "length of time in the row’s record that were at or below the change since November 2022."), rule_short=_SHORT),
}

BTOS_URL = "https://www.census.gov/hfp/btos/downloads/National.xlsx"
BLS = "https://download.bls.gov/pub/time.series/"
BEA_API = "https://apps.bea.gov/api/data/"
Z1_ZIP = "https://www.federalreserve.gov/releases/z1/current/z1_csv_files.zip"   # the same file the Markets part reads


# ── fetching ─────────────────────────────────────────────────────────────────────────────────
def http_get(url: str, ua: str = UA, timeout: int = 90, retries: int = 3) -> bytes:
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:                      # noqa: BLE001 — retried, then raised
            last = e
            time.sleep(2 * (i + 1))
    raise RuntimeError(f"fetch failed: {url.split('?')[0]}: {last}")


def env_key(name: str) -> str:
    v = os.environ.get(name, "").strip()
    if v:
        return v
    f = Path.home() / ".config" / "macro-dashboard" / ".env"
    if f.exists():
        for line in f.read_text().splitlines():
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError(f"{name} is not set")


def chart_file(slug: str) -> dict:
    return json.loads((REPO / "data" / f"{slug}.json").read_text())


def col_points(chart: dict, col: str) -> list[tuple[str, float]]:
    return [(r["date"], float(r[col])) for r in chart["data"] if r.get(col) is not None]


def xlsx_sheet(blob: bytes, name: str) -> list[dict]:
    """Rows of one named sheet of an .xlsx, each {column letter: value}. Standard library only."""
    z = zipfile.ZipFile(io.BytesIO(blob))
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        ss = z.read("xl/sharedStrings.xml").decode("utf-8", "replace")
        shared = ["".join(re.findall(r"<t[^>]*>([^<]*)</t>", si))
                  for si in re.findall(r"<si>(.*?)</si>", ss, re.S)]
    wb = z.read("xl/workbook.xml").decode("utf-8", "replace")
    rels = z.read("xl/_rels/workbook.xml.rels").decode("utf-8", "replace")
    rid = None
    for tag in re.findall(r"<sheet [^>]*>", wb):
        nm = re.search(r'name="([^"]*)"', tag)
        if nm and nm.group(1) == name:
            rid = re.search(r'r:id="([^"]*)"', tag).group(1)
    if rid is None:
        raise RuntimeError(f"sheet {name!r} not found")
    target = None
    for tag in re.findall(r"<Relationship [^>]*>", rels):
        if re.search(rf'Id="{re.escape(rid)}"', tag):
            target = re.search(r'Target="([^"]*)"', tag).group(1)
    path = target.lstrip("/") if target.startswith("/") else "xl/" + target
    sheet = z.read(path).decode("utf-8", "replace")
    rows = []
    for rxml in re.findall(r"<row[^>]*>(.*?)</row>", sheet, re.S):
        row = {}
        for cxml in re.findall(r"<c [^>]*?/>|<c [^>]*?>.*?</c>", rxml, re.S):
            ref = re.search(r'r="([A-Z]+)(\d+)"', cxml)
            if not ref:
                continue
            v = re.search(r"<v>([^<]*)</v>", cxml)
            if v is None:
                t = re.search(r"<t[^>]*>([^<]*)</t>", cxml)
                if t:
                    row[ref.group(1)] = t.group(1).strip()
                continue
            row[ref.group(1)] = shared[int(v.group(1))].strip() if 't="s"' in cxml else v.group(1).strip()
        rows.append(row)
    return rows


def excel_date(serial: str) -> dt.date:
    return dt.date(1899, 12, 30) + dt.timedelta(days=int(float(serial)))


def bls_series(path: str, wanted: set[str]) -> dict[str, dict[tuple[int, str], float]]:
    """{series id: {(year, period): value}} from one BLS flat file."""
    out = {s: {} for s in wanted}
    for line in http_get(BLS + path).decode("utf-8", "replace").splitlines()[1:]:
        p = line.split("\t")
        if len(p) < 4:
            continue
        sid = p[0].strip()
        if sid in out:
            try:
                out[sid][(int(p[1]), p[2].strip())] = float(p[3])
            except ValueError:
                pass
    missing = [s for s in wanted if not out[s]]
    if missing:
        raise RuntimeError(f"{path}: no data for {missing}")
    return out


_BEA = {}


def bea_table(table: str) -> dict[str, dict[str, float]]:
    """{line number: {'YYYY-MM-01' (first month of the quarter): value}} for a quarterly NIPA table."""
    if table in _BEA:
        return _BEA[table]
    q = urllib.parse.urlencode({"UserID": env_key("BEA_API_KEY"), "method": "GetData",
                                "datasetname": "NIPA", "TableName": table, "Frequency": "Q",
                                "Year": "ALL", "ResultFormat": "JSON"})
    try:
        res = json.loads(http_get(f"{BEA_API}?{q}"))["BEAAPI"]["Results"]
        data = res["Data"]
    except RuntimeError:
        raise
    except Exception as e:                           # noqa: BLE001
        raise RuntimeError(f"BEA {table}: unexpected answer ({e})")
    out: dict[str, dict[str, float]] = {}
    names = {}
    for r in data:
        y, qn = r["TimePeriod"].split("Q")
        out.setdefault(r["LineNumber"], {})[f"{y}-{3 * int(qn) - 2:02d}-01"] = float(r["DataValue"].replace(",", ""))
        names[r["LineNumber"]] = r["LineDescription"]
    out["_names"] = names
    _BEA[table] = out
    return out


def bea_line(table: str, description: str) -> dict[str, float]:
    t = bea_table(table)
    hits = [ln for ln, nm in t["_names"].items() if nm.strip().lower() == description.lower()]
    if not hits:
        raise RuntimeError(f"BEA {table}: no line named {description!r}")
    return t[sorted(hits, key=int)[0]]


def gdp_nominal() -> dict[str, float]:
    """Nominal GDP, $ millions at an annual rate, by quarter (BEA Table 1.1.5, line 1)."""
    return bea_line("T10105", "Gross domestic product")


def quarter_of(date: str) -> str:
    y, m = int(date[:4]), int(date[5:7])
    return f"{y}-{3 * ((m - 1) // 3) + 1:02d}-01"


def gdp_for(date: str, gdp: dict[str, float]) -> tuple[float, bool]:
    """GDP of the quarter a month falls in; the latest published quarter when that one is not out
    yet (returns True as the second value in that case)."""
    q = quarter_of(date)
    if q in gdp:
        return gdp[q], False
    last = max(gdp)
    if q > last:
        return gdp[last], True
    raise RuntimeError(f"no GDP for {q}")


# ── the rows ─────────────────────────────────────────────────────────────────────────────────
# Each returns a dict: id, label, what, units, unit ('%', 'pp', 'index'), decimals, freq
# ('monthly' | 'quarterly' | 'biweekly'), tab, tab_label, source, source_url, note, points.

def row_use() -> dict:
    rows = xlsx_sheet(http_get(BTOS_URL, ua=BROWSER_UA), "Response Estimates")
    hdr = rows[0]
    periods = {c: v for c, v in hdr.items() if re.fullmatch(r"\d{6}", str(v))}
    dates = {}
    for r in xlsx_sheet(http_get(BTOS_URL, ua=BROWSER_UA), "Collection and Reference Dates")[1:]:
        smp = r.get("D")
        # column F, “Col End”: the last day of collection — the date the Census Bureau's own AI files
        # give each reading, and the one the Productivity and use tab prints
        if smp and re.fullmatch(r"\d{6}(\.0)?", str(smp)) and r.get("F"):
            dates[str(int(float(smp)))] = excel_date(r["F"]).isoformat()
    yes = [r for r in rows[1:] if str(r.get("A")).split(".")[0] == "7" and r.get("D") == "Yes"]
    if len(yes) != 1 or "in any of its business functions" not in yes[0].get("B", ""):
        raise RuntimeError("BTOS: the AI-use question (7, Yes) was not found where expected")
    pts = []
    for c, per in periods.items():
        v = str(yes[0].get(c, "")).strip()
        m = re.fullmatch(r"(\d+(?:\.\d+)?)%?", v)
        if m and per in dates:
            x = float(m.group(1))
            pts.append((dates[per], x if "%" in v else x * 100))
    pts.sort()
    # the question as the Census Bureau's file words it tonight (its first sentence), quoted not paraphrased
    asked = re.split(r"(?<=\?)\s", yes[0]["B"].strip())[0].replace('"', "")
    return dict(
        id="use", label="Firms using AI", what="Share of U.S. firms that used AI in the past two weeks",
        units="Percent of firms", unit="%", decimals=1, freq="biweekly", tab="prod", tab_label="Productivity and use",
        source="Census Bureau, Business Trends and Outlook Survey", source_url="https://www.census.gov/hfp/btos",
        note=("Each reading covers two weeks and is dated by the last day the Census Bureau collected answers. "
              "The survey has asked this question — AI used in any business function — since November 2025, "
              "so the record is short and the change shown is from the first reading. An earlier, narrower "
              "question (AI used to produce goods or services) is not comparable and is left out. "
              f"The question as the Census Bureau’s file words it: “{asked}”"),
        points=pts)


def row_investment(gdp: dict[str, float]) -> dict:
    ipe = bea_line("T50305", "Information processing equipment")
    sw = bea_line("T50305", "Software")
    pts = [(q, 100 * (ipe[q] + sw[q]) / gdp[q]) for q in sorted(gdp) if q in ipe and q in sw]
    return dict(
        id="investment", label="Tech investment", what="Business investment in information processing equipment and software",
        units="Percent of GDP", unit="%", decimals=2, freq="quarterly", tab="inv", tab_label="Investment and trade",
        source="Bureau of Economic Analysis, national accounts (Tables 5.3.5 and 1.1.5)",
        source_url="https://www.bea.gov/data/gdp/gross-domestic-product",
        note="Information processing equipment plus software, both in current dollars, divided by GDP.",
        points=pts)


def row_datacenters(gdp: dict[str, float]) -> dict:
    pts, stale = [], False
    for d, v in col_points(chart_file("office-data-center-construction"), "dc"):
        g, s = gdp_for(d, gdp)
        stale = stale or s
        pts.append((d, 100 * v * 1000 / g))          # $ billions at an annual rate over $ millions
    return dict(
        id="datacenters", label="Data-center construction", what="Private construction spending on data centers",
        units="Percent of GDP", unit="%", decimals=2, freq="monthly", tab="inv", tab_label="Investment and trade",
        source="Census Bureau, Value of Construction Put in Place; Bureau of Economic Analysis",
        source_url="https://www.census.gov/construction/c30/c30index.html",
        note=("Monthly spending at an annual rate, divided by GDP for the quarter. The Census Bureau has "
              "reported data centers separately since 2014. Buildings only: the equipment inside is in "
              "the tech-investment row." + (" Months of a quarter whose GDP is not yet published use the latest quarter’s GDP." if stale else "")),
        points=pts)


def row_imports(gdp: dict[str, float]) -> dict:
    pts, stale = [], False
    for d, v in col_points(chart_file("data-center-imports-monthly"), "value"):
        g, s = gdp_for(d, gdp)
        stale = stale or s
        pts.append((d, 100 * v * 12 * 1000 / g))
    return dict(
        id="imports", label="Data-center imports", what="Imports of data-center goods (computers, computer accessories, semiconductors and telecommunications equipment)",
        units="Percent of GDP", unit="%", decimals=2, freq="monthly", tab="inv", tab_label="Investment and trade",
        source="Census Bureau and Bureau of Economic Analysis, U.S. International Trade in Goods and Services",
        source_url="https://www.census.gov/foreign-trade/Press-Release/current_press_release/index.html",
        note=("Seasonally adjusted monthly imports at an annual rate, divided by GDP for the quarter; "
              "the monthly record used here begins in 2019." + (" Months of a quarter whose GDP is not yet published use the latest quarter’s GDP." if stale else "")),
        points=pts)


def z1_stock_value() -> tuple[dict[str, float], str]:
    """({first month of the quarter: $ millions}, the release's date) — the market value of all U.S.
    corporate stock, from table F51_1_s of the Federal Reserve's zip of CSVs for its CURRENT Z.1
    release: equities issued by nonfinancial corporations (LM103164105) plus those issued by
    domestic financial sectors (LM793164105), less closed-end funds (LM554090005) and
    exchange-traded funds (LM564090005), whose shares are claims on other stock. Privately held
    companies are in it. (Checked 2026-12-08 against every quarter since 1952 of the chartbook's
    frozen chart file us-stock-market-value-gdp, which this row used to read: the largest
    difference is 0.05 point of GDP, which is that file's rounding.)"""
    z = zipfile.ZipFile(io.BytesIO(http_get(Z1_ZIP, timeout=240)))
    name = "csv/F51_1_s.csv"
    rows = [r for r in csv.reader(io.StringIO(z.read(name).decode("utf-8", "replace"))) if r]
    head = [h.strip().strip('"') for h in rows[0]]
    plus, minus = ["LM103164105.Q", "LM793164105.Q"], ["LM554090005.Q", "LM564090005.Q"]
    missing = [c for c in plus + minus if c not in head]
    if missing:
        raise RuntimeError(f"Z.1 zip, table F51_1_s: series not found: {missing}")
    jp, jm = [head.index(c) for c in plus], [head.index(c) for c in minus]
    out = {}
    for r in rows[1:]:
        m = re.fullmatch(r"(\d{4}):Q([1-4])", r[0].strip())
        if not m:
            continue
        try:
            v = sum(float(r[k]) for k in jp) - sum(float(r[k]) for k in jm)
        except (ValueError, IndexError):
            continue
        out[f"{m.group(1)}-{3 * int(m.group(2)) - 2:02d}-01"] = v
    if len(out) < 200:
        raise RuntimeError(f"Z.1: only {len(out)} quarters of corporate equities")
    stamp = z.getinfo(name).date_time
    return out, f"{stamp[0]}-{stamp[1]:02d}-{stamp[2]:02d}"


def row_stocks(gdp: dict[str, float]) -> dict:
    val, released = z1_stock_value()
    pts = [(q, 100 * val[q] / gdp[q]) for q in sorted(val) if q in gdp]
    if not pts:
        raise RuntimeError("stocks: no quarter with both a market value and GDP")
    rel = dt.date.fromisoformat(released)
    return dict(
        id="stocks", label="Stock-market value", what="Market value of all U.S. corporate stock",
        units="Percent of GDP", unit="%", decimals=0, freq="quarterly", tab="mkt", tab_label="Markets",
        source="Federal Reserve Board, Financial Accounts of the United States; Bureau of Economic Analysis",
        source_url="https://www.federalreserve.gov/releases/z1/",
        note=("End-of-quarter market value of the stock of all U.S. corporations, privately held companies included and "
              "shares of closed-end and exchange-traded funds left out, divided by GDP. The Federal Reserve publishes "
              "each quarter about ten weeks after it ends; this reading is from its release of "
              f"{rel.strftime('%B')} {rel.day}, {rel.year}."),
        points=pts)


def _part_file(name: str) -> dict | None:
    """Another part's built file, if it is in this checkout (the lead re-runs this builder after
    merging the parts). Never fatal: a row that depends on it is simply left out."""
    f = REPO / "lab" / "ai-monitor" / name
    try:
        return json.loads(f.read_text()) if f.exists() else None
    except Exception:                                # noqa: BLE001
        return None


def row_seven() -> dict | None:
    """The seven largest AI companies' share of U.S. stock-market value, from the Markets part's
    markets.json: `seven.daily` (every trading day from January 2, 2019) and `seven.bases`.

    The board reads one reading a month — the one on the latest reading's day of the month, or the
    trading day before it — so a month earlier and a year earlier are the same day of the month, by
    date. Two things are taken from the Markets file as it states them, so the board and the Markets
    tab never print different starting figures for the same series:
      * November 2022 is read on November 30, 2022 (the day ChatGPT was released, and the Markets
        tab's own starting day), not on the month's usual day;
      * the 2019 average is over every trading day of 2019 (`base_fixed` below; the monthly readings
        of 2019 still say where 2019 sits in the record, and how long ago it ended)."""
    m = _part_file("markets.json")
    try:
        sv = m["seven"]
        c = sv["share"]                              # the chart file the Markets tab draws: source, address, note
        daily = list(zip(sv["daily"]["dates"], sv["daily"]["share"]))
        if daily[0][0] > BASE_YEAR + "-01-31" or daily[-1] != (c["data"][-1]["date"], c["data"][-1]["share"]):
            return None                              # not the file with the 2019 history, or its two series disagree
        day = daily[-1][0][8:10]                     # the latest reading's day of the month
        pick = {}
        for d, v in daily:                           # ascending dates
            if d[8:10] <= day or d[:7] not in pick or d[:7] == REF[:7]:   # the last reading on or before that day;
                pick[d[:7]] = (d, v)                 # November 2022: its last trading day, the 30th
        pts = [pick[k] for k in sorted(pick)]
        b19, b22 = sv["bases"]["2019"], sv["bases"]["2022"]
        if pick[REF[:7]] != ("2022-11-30", b22["totals"]["share_base"]) or b19["days"] < 240:
            raise RuntimeError("the Markets file’s November 30, 2022 share is not the one in its daily series")
        if len(pts) < 13 or not c.get("sourceUrl"):
            return None
        return dict(
            id="seven", label="Seven AI companies", what="The seven largest AI companies’ share of U.S. stock-market value",
            units="Percent of U.S. stock-market value", unit="%", decimals=1, freq="monthly", date_fmt="day", tab="mkt", tab_label="Markets",
            source=c["source"].replace("; Econvitals calculations.", "").rstrip("."), source_url=c["sourceUrl"],
            note=("One reading a month from January 2019, on the same day of the month as the latest one (or the trading day "
                  "before it); November 2022 is read on November 30, the day ChatGPT was released. The 2019 average is the "
                  "seven companies’ average value over every trading day of 2019 as a share of the market’s, as on the Markets tab. "
                  + c.get("note", "")),
            base_fixed={"2019": dict(value=b19["totals"]["share_base"], ref_from=b19["from"], ref_to=b19["to"], ref_n=b19["days"])},
            points=pts)
    except Exception:                                # noqa: BLE001 — another part's file; never fatal
        return None


def _grad_history(pts: list[tuple[str, float]]) -> str:
    """One sentence on the recent-graduate gap's whole record, said only when the series bears it out:
    the gap rose from its first reading to December 2019 and again from then to the latest reading, and
    by more per year in the first stretch. (Its level is high in its record while its change since 2019
    is low among its own past changes; both follow from this.) Returns "" when any part is not true."""
    at = dict(pts)
    d0, v0 = pts[0]
    d1, v1 = pts[-1]
    mid = f"{BASE_YEAR}-12-01"
    if mid not in at or not d0 < mid < d1:
        return ""
    months = lambda a, b: (int(b[:4]) - int(a[:4])) * 12 + int(b[5:7]) - int(a[5:7])
    up_a, up_b = at[mid] - v0, v1 - at[mid]
    yrs_a, yrs_b = months(d0, mid) / 12, months(mid, d1) / 12
    if not (up_a > 0 and up_b > 0 and up_a / yrs_a > up_b / yrs_b):
        return ""
    name = lambda d: f"{dt.date.fromisoformat(d):%B %Y}"
    return (f"The gap has risen through its whole record, faster before {BASE_YEAR} than since: by {up_a:.1f} percentage points "
            f"from {name(d0)} to December {BASE_YEAR} ({up_a / yrs_a:.2f} a year) and by {up_b:.1f} from then to {name(d1)} "
            f"({up_b / yrs_b:.2f} a year).")


def survey_rows() -> list[dict]:
    """Two survey measures from the Jobs part's jobs.json (`charts.recent_grad_gap`, `charts.share_losing`).
    The second carries its comparison group — the least exposed fifth of occupations — as `beside`, so
    the board never shows the exposed occupations' figure alone: many occupations lose jobs in any
    year, and the question is whether the exposed ones do so more than the rest."""
    j = _part_file("jobs.json")
    out = []
    spec = [("recent_grad_gap", "gap", None, "jobs-grad-gap", "Recent-graduate unemployment gap",
             "Unemployment rate of recent college graduates minus the rate for all workers", "Percentage points, 12-month average", "pp", 2),   # two places: +1.02, +0.97 from +0.05 (at one, +1.0, +1.0, +0.1 do not add up)
            ("share_losing", "top", "bottom", "jobs-share-losing", "Exposed occupations losing jobs",
             "Share of heavily exposed occupations losing jobs, with the least exposed occupations beside it", "Percent of occupations", "%", 1)]
    for key, col, other, rid, label, what, units, unit, dec in spec:
        try:
            c = j["charts"][key]
            pts = col_points(c, col)
            if len(pts) < 24 or not c.get("sourceUrl"):
                continue
            row = dict(id=rid, label=label, what=what, units=units, unit=unit, decimals=dec, freq="monthly",
                       avg12=True, tab="jobs", tab_label="Jobs", source=c["source"].replace("; Econvitals calculations.", "").rstrip("."),
                       source_url=c["sourceUrl"], note=c.get("note", ""), points=pts)
            if key == "recent_grad_gap":
                row["note"] = (row["note"] + " " + _grad_history(pts)).strip()
            if other:
                opts = dict(col_points(c, other))
                if pts[-1][0] not in opts:
                    continue                         # never the exposed figure without its comparison
                row["beside"] = dict(label="Least exposed occupations", short="least exposed", points=opts)
                # the chart file's own note says “Above 50, losing jobs is the norm among exposed occupations
                # rather than the exception”, which is as true of unexposed ones; the board says which is higher
                top, bot = pts[-1][1], opts[pts[-1][0]]
                rel = "higher" if bot > top else "lower" if bot < top else "the same"
                row["note"] = (f"In the latest reading the share is {top:.1f} percent among the most exposed fifth of occupations and "
                               f"{bot:.1f} percent among the least exposed fifth: {'the same' if rel == 'the same' else rel + ' among the least exposed'}. "
                               "Occupations lose jobs in any year for many reasons, so the comparison with the least exposed fifth "
                               "says more than the level. "
                               + re.sub(r"\s*Above 50, losing jobs is the norm[^.]*\.", "", c.get("note", "")))
            out.append(row)
        except Exception:                            # noqa: BLE001
            continue
    return out


def row_electricity() -> dict:
    elec = bls_series("cu/cu.data.12.USHousing", {"CUSR0000SEHF01"})["CUSR0000SEHF01"]
    allp = bls_series("cu/cu.data.1.AllItems", {"CUSR0000SA0"})["CUSR0000SA0"]
    rel = {}
    for (y, p), v in elec.items():
        if p.startswith("M") and p != "M13" and (y, p) in allp:
            rel[f"{y}-{int(p[1:]):02d}-01"] = v / allp[(y, p)]
    if REF not in rel:
        raise RuntimeError("electricity: no November 2022 reading")
    # the ratio itself; read_by_rule sets it to 100 at each base (`index`), so the row has an index for
    # the 2019 average and one for November 2022, and `units` / `note` name the base in words
    pts = [(d, rel[d]) for d in sorted(rel)]
    return dict(
        id="electricity", label="Electricity prices", what="Consumer price of electricity relative to consumer prices overall",
        units="Index, {base} = 100", unit="index", index=True, decimals=1, freq="monthly", tab="inv", tab_label="Investment and trade",
        source="Bureau of Labor Statistics, Consumer Price Index", source_url="https://www.bls.gov/cpi/",
        note=("The seasonally adjusted consumer price index for electricity divided by the index for all items. "
              "A reading of 105 means electricity has risen 5 percent more than prices overall since {since}."),
        points=pts)


def _start_caveat(rec: list[tuple[str, float]], v0: float, kind: str, d0: str, end: str) -> str:
    """One sentence for a row whose base sits close to an extreme of its own record, so the change
    since then says as much about the starting point as about what came after. Computed for each
    base: the base reading (`v0`: “the reading for November 2022”, or “the 2019 average” when
    `kind` is "average"), its rank in the record since 1990, and the record low (or high) with its date.
    Empty unless the base reading is in the lowest (highest) tenth."""
    if len(rec) < 40:
        return ""
    vals = [v for _, v in rec]
    share = share_at_or_below(vals, v0)
    if end == "low" and share <= 10:
        dx, vx = min(rec, key=lambda p: p[1])
        word = "lowest"
    elif end == "high" and share >= 90:
        dx, vx = max(rec, key=lambda p: p[1])
        word = "highest"
    else:
        return ""
    def when(d):
        y, m = int(d[:4]), int(d[5:7])
        if len({p[0][5:7] for p in rec}) <= 4:
            return f"the {['first', 'second', 'third', 'fourth'][(m - 1) // 3]} quarter of {y}"
        return f"{dt.date(y, m, 1).strftime('%B')} {y}"
    num = lambda v: f"{v:.1f}".replace("-", "−")      # a true minus sign, as everywhere on the page
    said = f"the {d0[:4]} average" if kind == "average" else f"the reading for {when(d0)}"
    return (f" The comparison starts from an unusual point: {said}, {num(v0)} percent, was in the "
            f"{word} tenth of this row’s readings since 1990 (the {word}, {num(vx)} percent, was in {when(dx)}), so part of the "
            f"change since then is a return from that {'low' if end == 'low' else 'high'}.")


def row_productivity() -> dict:
    idx = bls_series("pr/pr.data.1.AllData", {"PRS85006093"})["PRS85006093"]
    q = {(y, int(p[2])): v for (y, p), v in idx.items() if re.fullmatch(r"Q0[1-4]", p)}
    pts = []
    for (y, n) in sorted(q):
        if (y - 1, n) in q:
            pts.append((f"{y}-{3 * n - 2:02d}-01", 100 * (q[(y, n)] / q[(y - 1, n)] - 1)))
    a, b = q.get((2007, 4)), q.get((2019, 4))
    pace = 100 * ((b / a) ** (1 / 12) - 1) if a and b else None
    return dict(
        id="productivity", label="Productivity growth", what="Output per hour in the nonfarm business sector, change over four quarters",
        units="Percent change from a year earlier", unit="%", decimals=1, freq="quarterly", tab="prod", tab_label="Productivity and use",
        source="Bureau of Labor Statistics, Productivity and Costs", source_url="https://www.bls.gov/productivity/",
        note=("Growth over four quarters." + (f" For comparison, productivity grew {pace:.1f} percent a year from the fourth quarter of 2007 to the fourth quarter of 2019." if pace is not None else "")), caveat_end="low",
        # the same pace unrounded, from the index: the Productivity and use tab subtracts it from the growth
        # since the benchmark (a pace already rounded to 1.5 made that difference +0.9 where it is +0.8)
        extra=dict(pace_2007q4_2019q4=round(pace, 4)) if pace is not None else None,
        points=pts)


def row_unemployment() -> dict:
    series = dict(col_points(chart_file("unemployment-rate-10yr-ma"), "rate"))
    series.update(dict(col_points(chart_file("unemployment-rate"), "rate")))
    return dict(
        id="unemployment", label="Unemployment rate", what="Unemployment rate, all workers 16 and older",
        units="Percent", unit="%", decimals=1, freq="monthly", tab="jobs", tab_label="Jobs",
        source="Bureau of Labor Statistics, Current Population Survey", source_url="https://www.bls.gov/cps/",
        note="Seasonally adjusted.", caveat_end="low", points=sorted(series.items()))


def _solve(A: list[list[float]], B: list[list[float]]) -> list[list[float]]:
    """X with A X = B, by Gauss-Jordan elimination with partial pivoting."""
    n = len(A)
    M = [list(A[i]) + list(B[i]) for i in range(n)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(M[r][c]))
        M[c], M[p] = M[p], M[c]
        d = M[c][c]
        M[c] = [x / d for x in M[c]]
        for r in range(n):
            if r != c and M[r][c]:
                f = M[r][c]
                M[r] = [x - f * y for x, y in zip(M[r], M[c])]
    return [row[n:] for row in M]


TREND_ENGINE = "tools/trend-gaps/industries-engine.js"     # in the site repository
_ENGINE_JS = r"""
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
const [enginePath, dataPath, refMonth] = process.argv.slice(-3);
const E = await import(pathToFileURL(enginePath).href);
const D = JSON.parse(readFileSync(dataPath, 'utf8'));
const P = E.makePanel(D), s = P.idx(D.post.fit[0]), e = P.idx(D.post.fit[1]);
const table = E.gapTable(P, E.fitWindow(P, s, e), true), w = E.weights(P, P.T - 1), out = {};
for (const g of D.groups) {
  const path = E.groupPath(table, g.members.map(c => P.col.get(c)), w, P.T);
  out[g.id] = { latest: E.pct(path[P.T - 1]), ref: E.pct(path[P.idx(refMonth)]) };
}
console.log(JSON.stringify(out));
"""


def _site_checkout() -> Path | None:
    """A checkout of the site repository beside this one, for the engine check: $ECONVITALS_SITE,
    or a sibling folder named site / econvitals-site. None when there is none (the daily Action)."""
    cands = [os.environ.get("ECONVITALS_SITE", "")] + [str(REPO.parent / n) for n in ("site", "econvitals-site")]
    for c in cands:
        if c and (Path(c) / TREND_ENGINE).exists():
            return Path(c)
    return None


def trend_engine_check(d: dict, mine: dict[str, dict[str, float]]) -> str:
    """Raise unless the two rows equal what the Industries view shows. Two checks:
    1. Always: recomputed with weights as of the Industries file's own `post.asof` month, the group
       gaps at that month and at November 2022 must equal `post.groups` in the file (the numbers the
       Industries builder printed with the same method) to the rounding printed there.
    2. When a site checkout and node are at hand: the site's own engine is run on the same file and
       the latest and November 2022 values must agree to a millionth of a point.
    Returns a sentence saying which checks ran, for meta.checks."""
    said = []
    post = d["post"]
    for gid, got in mine["_post"].items():
        want = post["groups"][gid][:2]
        if any(abs(round(g, 1) - w) > 0.051 for g, w in zip(got, want)):
            raise RuntimeError(f"jobs against trend, {gid}: {got} at {post['asof']} and {post['ref']} against the "
                               f"Industries file's own {want}")
    said.append(f"equal to the Industries file’s own figures for {post['asof']} and {post['ref']}")
    site, node = _site_checkout(), shutil.which("node")
    if site and node:
        r = subprocess.run([node, "--input-type=module", "-e", _ENGINE_JS, str(site / TREND_ENGINE),
                            str(REPO / "tools" / "trend-gaps" / "industries.json"), REF[:7]],
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            raise RuntimeError(f"jobs against trend: the site's engine did not run ({r.stderr.strip()[:200]})")
        eng = json.loads(r.stdout)
        for gid in ("tech", "gpt10"):
            for k in ("latest", "ref"):
                if abs(eng[gid][k] - mine[gid][k]) > 1e-6:
                    raise RuntimeError(f"jobs against trend, {gid} {k}: {mine[gid][k]:.6f} here against "
                                       f"{eng[gid][k]:.6f} from the site's engine")
        said.append("equal to the site’s industries engine at the latest month and November 2022")
    return "Jobs against trend: " + "; ".join(said) + "."


TREND_CHECK: list[str] = []


def trend_gap_rows() -> list[dict]:
    """Jobs against trend for two groups of the Industries data file, by exactly the arithmetic of
    the Industries view (site: tools/trend-gaps/industries-engine.js — fitWindow, gapTable with
    rel = true, weights, groupPath): each industry's log employment less a line with calendar-month
    effects fitted to March 2015–February 2020, averaged over three months, less the same gap for
    total private jobs, then averaged across the group's industries with ONE set of weights at
    every date — each industry's average jobs over the twelve months ending at the latest month.
    So the board's numbers are the view's numbers at every date (and, like the view's, the whole
    path is revised a little each month as the weights move)."""
    d = json.loads((REPO / "tools" / "trend-gaps" / "industries.json").read_text())
    y0, m0 = int(d["first"][:4]), int(d["first"][5:7])
    T = d["months"]
    months = [f"{y0 + (m0 - 1 + i) // 12}-{(m0 - 1 + i) % 12 + 1:02d}" for i in range(T)]
    pos = {m: i for i, m in enumerate(months)}
    s, e = pos[d["post"]["fit"][0]], pos[d["post"]["fit"][1]]

    def design(i: int) -> list[float]:
        moy = int(months[i][5:7])
        return [1.0, float(i - s)] + [1.0 if moy == k else 0.0 for k in range(2, 13)]

    X = [design(i) for i in range(s, e + 1)]
    k = len(X[0])
    XtX = [[sum(r[a] * r[b] for r in X) for b in range(k)] for a in range(k)]
    P = _solve(XtX, [[r[a] for r in X] for a in range(k)])        # (X'X)^-1 X'   (k x n)
    D = [design(i) for i in range(T)]

    def gap3(v: list[float]) -> list[float | None]:
        """The 3-month average of log jobs less the fitted trend; None where a month is missing."""
        lg = [math.log(x) if x and x > 0 else None for x in v]
        if any(x is None for x in lg[s:e + 1]):
            return [None] * T
        beta = [sum(P[a][j] * lg[s + j] for j in range(e - s + 1)) for a in range(k)]
        g = [None if lg[i] is None else lg[i] - sum(D[i][a] * beta[a] for a in range(k)) for i in range(T)]
        return [None if i < 2 or None in (g[i], g[i - 1], g[i - 2]) else (g[i] + g[i - 1] + g[i - 2]) / 3 for i in range(T)]

    tot = gap3(d["total"]["v"])
    ind = {x["c"]: x for x in d["ind"]}
    groups = {g["id"]: g for g in d["groups"]}
    rel: dict[str, list[float | None]] = {}

    def weights(a: int) -> dict[str, float | None]:
        out = {}
        for c, x in ind.items():
            w = x["v"][a - 11:a + 1]
            out[c] = None if a < 11 or any(z is None for z in w) else sum(w) / 12
        return out

    def path(gid: str, w: dict) -> list[float | None]:
        out = []
        for t in range(T):
            num = den = 0.0
            for c in groups[gid]["members"]:
                if c not in rel:
                    g3 = gap3(ind[c]["v"])
                    rel[c] = [None if g3[i] is None or tot[i] is None else g3[i] - tot[i] for i in range(T)]
                v = rel[c][t]
                if v is not None and w[c] is not None:
                    num += w[c] * v
                    den += w[c]
            out.append(100 * (math.exp(num / den) - 1) if den > 0 else None)
        return out

    w_last = weights(T - 1)
    w_post = weights(pos[d["post"]["asof"]])
    mine: dict = {"_post": {}}
    out = []
    spec = [("tech", "jobs-tech", "Computer and software jobs",
             "Jobs in the heavily AI-exposed computer and software industries against their pre-pandemic trend, relative to all private jobs"),
            ("gpt10", "jobs-exposed", "Jobs in AI-exposed industries",
             "Jobs in the 10 percent of industries most exposed to AI against their pre-pandemic trend, relative to all private jobs")]
    start = s + 2                                    # the first month with a three-month average inside the fit
    for gid, rid, label, what in spec:
        g = groups[gid]
        p = path(gid, w_last)
        pp = path(gid, w_post)
        mine[gid] = dict(latest=p[T - 1], ref=p[pos[REF[:7]]])
        mine["_post"][gid] = [pp[pos[d["post"]["asof"]]], pp[pos[d["post"]["ref"]]]]
        pts = [(months[t] + "-01", p[t]) for t in range(start, T) if p[t] is not None]
        out.append(dict(
            id=rid, label=label, what=what, units="Percent against trend, relative to all private jobs", unit="%", decimals=1, freq="monthly",
            tab="jobs", tab_label="Jobs", source="Bureau of Labor Statistics, Current Employment Statistics",
            source_url="https://www.bls.gov/ces/",
            note=(f"{g['desc']} {len(g['members'])} industries. The number is not the distance of these jobs from their own trend: it is "
                  "that distance less the same distance for all private jobs, so a reading of −5 means these industries are 5 percent "
                  "further below trend than private jobs as a whole. Each industry’s jobs are compared with a trend fitted to March 2015 "
                  "through February 2020, as a three-month average; industries are weighted by their jobs over the latest twelve months "
                  "at every date, so earlier months are revised slightly as the weights move. "
                  "The record begins in May 2015 and is zero on average before the pandemic by construction. "
                  "These are the numbers the Industries view of the Jobs tab shows for the same groups; that view shows every industry."),
            points=pts))
    TREND_CHECK[:] = [trend_engine_check(d, mine)]
    return out


# ── the rule, applied to every row ───────────────────────────────────────────────────────────
def share_at_or_below(xs: list[float], x: float) -> float:
    return 100 * sum(1 for v in xs if v <= x + 1e-12) / len(xs)


def period_index(freq: str, dates: list[str]) -> list[int]:
    """Each reading's place on its own calendar, so a change is counted back by DATE and never by
    position: months since year 0 for a monthly row, quarters for a quarterly one, and for the
    two-week survey the number of two-week steps from its first reading. A month with no reading
    (October 2025, when no CPI or household survey was published) leaves a hole in the index."""
    if freq == "monthly":
        return [int(d[:4]) * 12 + int(d[5:7]) - 1 for d in dates]
    if freq == "quarterly":
        return [int(d[:4]) * 4 + (int(d[5:7]) - 1) // 3 for d in dates]
    d0 = dt.date.fromisoformat(dates[0])
    return [round((dt.date.fromisoformat(d) - d0).days / 14) for d in dates]


def _base_pick(row: dict, rec: list[tuple[str, float]], base: str) -> tuple[str, int, int]:
    """(kind, first position, last position) of the base reading(s) in the record.
    "2019": the readings of calendar 2019 — all twelve months or all four quarters (`average`); for
            a row that is already a 12-month average (`avg12`), its December 2019 reading, which
            covers the same twelve months (`reading`).
    "2022": the reading for November 2022 — the quarter containing it for a quarterly row, the last
            reading on or before November 30 for the two-week survey (`reading`).
    A record that begins too late for the base is measured from its first reading (`first`)."""
    freq = row["freq"]
    if base == "2019":
        if row.get("avg12"):
            hit = [i for i, (d, _) in enumerate(rec) if d[:7] == BASE_YEAR + "-12"]
            if hit:
                return "reading", hit[0], hit[0]
        else:
            need = {"monthly": 12, "quarterly": 4}.get(freq)
            yr = [i for i, (d, _) in enumerate(rec) if d[:4] == BASE_YEAR]
            if need and len(yr) == need and yr[-1] - yr[0] == need - 1:
                return "average", yr[0], yr[-1]
        if rec[0][0] > BASE_YEAR + "-01-31":
            return "first", 0, 0
        raise RuntimeError(f"{row['id']}: the record does not hold all of {BASE_YEAR}")
    ref_key = quarter_of(REF) if freq == "quarterly" else REF
    i_ref = None
    if freq == "biweekly":
        before = [i for i, (d, _) in enumerate(rec) if d <= "2022-11-30"]
        i_ref = before[-1] if before else None
    else:
        for i, (d, _) in enumerate(rec):
            if d[:7] == ref_key[:7]:
                i_ref = i
    if i_ref is not None:
        return "reading", i_ref, i_ref
    if rec[0][0] > REF:
        return "first", 0, 0
    raise RuntimeError(f"{row['id']}: no reading for {REF_LABEL}")


SPAN_UNIT = {"monthly": "months", "quarterly": "quarters", "biweekly": "two-week periods"}


def _read(row: dict, pts: list[tuple[str, float]]) -> dict:
    """One row by the rule, for the points given: everything that does not depend on the base, and
    under `bases` one block for each base (see read_by_rule)."""
    rec = [(d, v) for d, v in pts if d >= RECORD_START]
    vals = [v for _, v in rec]
    d_last, v_last = rec[-1]
    idx = period_index(row["freq"], [d for d, _ in rec])
    if len(set(idx)) != len(idx):
        raise RuntimeError(f"{row['id']}: two readings in one period")
    at = {p: i for i, p in enumerate(idx)}           # period → position in the record

    def changes(lag: int) -> list[float]:
        """Every change in the record over exactly `lag` periods of the calendar (both ends published)."""
        return [vals[i] - vals[at[p - lag]] for i, p in enumerate(idx) if p - lag in at] if lag > 0 else []

    out = {key: row[key] for key in ("id", "label", "what", "units", "unit", "decimals", "freq", "tab", "tab_label",
                                     "source", "source_url", "note")}
    if row.get("date_fmt"):
        out["date_fmt"] = row["date_fmt"]
    if row.get("avg12"):
        out["avg12"] = True                          # each reading is a 12-month average
    if row.get("extra"):
        out["extra"] = row["extra"]                  # a figure another tab reads from this row, unrounded
    out.update(
        latest=round(v_last, 4), date=d_last,
        record_start=rec[0][0], n=len(rec),
        pct=round(share_at_or_below(vals, v_last), 1),
        high=round(max(vals), 4), high_date=rec[vals.index(max(vals))][0],
        low=round(min(vals), 4), low_date=rec[vals.index(min(vals))][0],
    )
    bes = row.get("beside")
    if bes:
        out["beside"] = dict(label=bes["label"], short=bes["short"], latest=round(bes["points"][d_last], 4))

    # ── the two bases ──
    bases = {}
    for base in BASES:
        kind, lo, hi = _base_pick(row, rec, base)
        w = hi - lo + 1                              # readings in the base: 12 months, 4 quarters, or 1
        v0 = sum(vals[lo:hi + 1]) / w
        # a base the row's own source states (the seven companies' 2019 average, over every trading day):
        # the figure and its dates are the source's; where the base sits in the record, how long ago it
        # ended and the changes it is ranked among still come from the row's own readings
        fixed = (row.get("base_fixed") or {}).get(base) if kind == "average" else None
        if fixed:
            v0 = fixed["value"]
        span = idx[-1] - idx[hi]                     # periods of the calendar from the base's last reading to the latest
        if row.get("date_fmt") == "day" and kind == "reading" and row["freq"] == "monthly":
            # a dated reading (November 30, 2022) is not on the month's usual day: count the months by the
            # calendar, so December 8 is 48 months after November 30 four years earlier, not 49
            span = round((dt.date.fromisoformat(d_last) - dt.date.fromisoformat(rec[hi][0])).days / 30.4375)
        change = v_last - v0
        # every change in the record measured the same way: a reading less the average of the `w`
        # readings that end `span` periods before it (w = 1: a plain change over `span` periods)
        same = [vals[i] - sum(vals[at[p - span - j]] for j in range(w)) / w
                for i, p in enumerate(idx) if all(p - span - j in at for j in range(w))] if span > 0 else []
        # how many stretches of this length the record holds end to end: the stretch runs from the base's
        # first reading to the latest one (span + w - 1 periods), the record from its first reading to its last
        apart = (idx[-1] - idx[0]) // (span + w - 1) if span > 0 else 0
        ranked = len(same) >= MIN_CHANGES and apart >= MIN_APART
        b = dict(
            kind=kind, since_first=kind == "first",
            ref_value=round(v0, 4), ref_from=fixed["ref_from"] if fixed else rec[lo][0],
            ref_to=fixed["ref_to"] if fixed else rec[hi][0], ref_n=fixed["ref_n"] if fixed else w,
            change=round(change, 4),
            span=span, span_unit=SPAN_UNIT[row["freq"]],
            # null when the record holds fewer than MIN_CHANGES such changes, or is too short to hold
            # MIN_APART of them that do not overlap (a percentile of a handful of episodes says nothing)
            pct_change=round(share_at_or_below(same, change), 1) if ranked else None,
            n_spans=len(same), n_apart=apart,
            # for “what moved”: the share of those changes that were no larger in size, up or down
            rank=round(100 * sum(1 for x in same if abs(x) <= abs(change) + 1e-12) / len(same), 1) if ranked else None,
            caveat=(_start_caveat(rec, v0, kind, rec[hi][0], row["caveat_end"]).strip()
                    if row.get("caveat_end") and kind != "first" else ""),
        )
        if kind == "reading" and base == "2019":
            b["ref_covers"] = f"the 12 months of {BASE_YEAR}"      # a 12-month average: its December reading is the year
        if bes:
            bp = bes["points"]
            got = [bp.get(rec[i][0]) for i in range(lo, hi + 1)]
            if all(x is not None for x in got):
                bv = sum(got) / w
                b["beside"] = dict(ref_value=round(bv, 4), change=round(bp[d_last] - bv, 4))
        bases[base] = b
    out["bases"] = bases

    # what moved: the change from the reading before, and from the reading one year earlier BY DATE,
    # each against the row's own record of changes over that length of the calendar (the share that
    # were no larger in size). “Year” is None, with the reason, when there was no reading a year
    # earlier — it is never quietly measured from a neighboring month.
    per_year = {"monthly": 12, "quarterly": 4, "biweekly": 26}[row["freq"]]
    moves, why = {}, {}
    for name, lag in (("prev", 1), ("year", per_year)):
        hist = changes(lag)
        if name == "prev":
            j, c = len(rec) - 2, v_last - vals[-2]   # the reading before, whatever its date (the date is printed)
            if idx[-1] - idx[-2] != 1:
                hist = hist + [c]
        else:
            j = at.get(idx[-1] - lag)
            c = None if j is None else v_last - vals[j]
        if j is None:
            moves[name] = None
            why[name] = "no reading was published a year earlier" if len(hist) >= 12 else "the record is too short"
        elif len(hist) < 13:
            moves[name] = None
            why[name] = "the record is too short"
        else:
            moves[name] = dict(change=round(c, 4), from_date=rec[j][0], from_value=round(vals[j], 4),
                               rank=round(100 * sum(1 for x in hist if abs(x) <= abs(c) + 1e-12) / len(hist), 1))
    out["moves"] = moves
    out["moves_why"] = why
    dec = max(2, row["decimals"] + 1)
    series = [dict(col="value", label=row["label"])]
    data = [dict(date=d, value=round(v, dec)) for d, v in rec]
    latest = dict(value=dict(date=d_last, value=round(v_last, dec)))
    if bes:
        series = [dict(col="value", label="Most exposed occupations"), dict(col="beside", label=bes["label"])]
        for r in data:
            if r["date"] in bes["points"]:
                r["beside"] = round(bes["points"][r["date"]], dec)
        latest["beside"] = dict(date=d_last, value=round(bes["points"][d_last], dec))
    out["chart"] = dict(
        title=row["what"], type="line", freq="monthly" if row["freq"] == "biweekly" else row["freq"],
        units=row["units"], source=row["source"] + ("." if row["id"] in ("use", "unemployment") else "; Econvitals calculations."),
        source_url=row["source_url"],
        note=row["note"], series=series, columns=[x["col"] for x in series],
        data=data, latest=latest)
    return out


# what an index row shows differently under each base (everything measured in index points)
INDEX_OVER = ("units", "note", "latest", "high", "low", "moves", "chart")
BASE_WORDS = {"2019": ("2019 average", "2019"), "2022": (REF_LABEL, REF_LABEL)}     # “Index, … = 100”, “since …”


def read_by_rule(row: dict) -> dict:
    """The row as the board reads it. Fields at the top do not depend on the base (the latest
    reading, its place in the record, the record's high and low, what moved, the history chart).
    `bases` holds, for "2019" and for "2022":
        kind          "average" (the readings of calendar 2019), "reading" (one reading) or "first"
                      (the record begins too late for the base: measured from its first reading)
        ref_value, ref_from, ref_to, ref_n     the base reading and the dates and count behind it
        change                                 the latest reading less the base
        pct_change, n_spans, span, span_unit   the share of the record's changes measured the same
                      way — from an average of `ref_n` readings to the reading `span` periods after
                      the last of them — at or below `change`; null with fewer than MIN_CHANGES of
                      them, or when the record holds fewer than MIN_APART stretches of that length
                      end to end (`n_apart`)
        rank          the share of those same changes no larger in size, up or down (“what moved”)
        caveat        a sentence when the base sits in the lowest tenth of the record (two rows)
        beside        the comparison group's base reading and change (one row)
        over          for an index row only: the fields of INDEX_OVER with the index set to 100 at
                      this base, replacing the ones at the top (which are the 2019 ones)"""
    pts = [(d, v) for d, v in row["points"] if v is not None and math.isfinite(v)]
    if len(pts) < 12:
        raise RuntimeError(f"{row['id']}: only {len(pts)} readings")
    if not row.get("index"):
        return _read(row, pts)
    raw = _read(row, pts)                            # on the ratio itself, only to find each base's reading
    views = {}
    for base in BASES:
        name, since = BASE_WORDS[base]
        scale = 100 / raw["bases"][base]["ref_value"] if raw["bases"][base]["ref_n"] == 1 else None
        if scale is None:                            # an average: from the unrounded readings
            b = raw["bases"][base]
            got = [v for d, v in pts if b["ref_from"] <= d <= b["ref_to"]]
            scale = 100 * len(got) / sum(got)
        else:
            scale = 100 / dict(pts)[raw["bases"][base]["ref_from"]]
        r = dict(row, units=row["units"].format(base=name), note=row["note"].format(since=since))
        views[base] = _read(r, [(d, v * scale) for d, v in pts])
    out = views[BASES[0]]
    for base in BASES:
        out["bases"][base] = dict(views[base]["bases"][base], over={k: views[base][k] for k in INDEX_OVER})
    return out


# The chain, in order. Each entry: (row id(s) for carry-forward, a function returning a row or rows).
def _plan(gdp_holder: dict) -> list[tuple[list[str], object]]:
    def gdp():
        if "g" not in gdp_holder:
            gdp_holder["g"] = gdp_nominal()
        return gdp_holder["g"]
    return [
        (["use"], row_use),
        (["investment"], lambda: row_investment(gdp())),
        (["datacenters"], lambda: row_datacenters(gdp())),
        (["imports"], lambda: row_imports(gdp())),
        (["stocks"], lambda: row_stocks(gdp())),
        (["seven"], row_seven),
        (["electricity"], row_electricity),
        (["productivity"], row_productivity),
        (["unemployment"], row_unemployment),
        (["jobs-tech", "jobs-exposed"], trend_gap_rows),
        ([], survey_rows),
    ]


# Charts shown under the board: an existing chart file (`file`), one of the board's own rows (`row`),
# or a chart another part of this page has built (`part` + `path` into its file).
KEY_CHARTS = [
    dict(id="ov-data-center-construction", file="office-data-center-construction-real", tab="inv", tab_label="Investment and trade",
         source_url="https://www.census.gov/construction/c30/c30index.html"),
    dict(id="ov-tech-investment", file="real-equipment-software", tab="inv", tab_label="Investment and trade",
         source_url="https://www.bea.gov/data/gdp/gross-domestic-product"),
    dict(id="ov-data-center-imports", file="data-center-imports-monthly", tab="inv", tab_label="Investment and trade",
         source_url="https://www.census.gov/foreign-trade/Press-Release/current_press_release/index.html"),
    dict(id="ov-trade-balance", file="trade-balance-data-centers-stack-since-2000", tab="inv", tab_label="Investment and trade",
         source_url="https://www.census.gov/foreign-trade/Press-Release/current_press_release/index.html"),
    # the board's own stock-value row, built above from the Federal Reserve's current release (the chart
    # file us-stock-market-value-gdp is a frozen snapshot and is no longer read)
    dict(id="ov-stock-value", row="stocks", title="The Value of U.S. Stocks Relative to GDP", tab="mkt", tab_label="Markets",
         source_url="https://www.federalreserve.gov/releases/z1/"),
    # the five companies' spending as the Markets part builds it from their filings (the chart file
    # hyperscaler-cash-flow-capex is a frozen snapshot one quarter behind and is no longer read)
    dict(id="ov-cash-flow-capex", part="markets", path=["financing", "flows"], tab="mkt", tab_label="Markets",
         source_url="https://www.sec.gov/search-filings"),
    dict(id="ov-productivity", file="productivity-vs-cbo", tab="prod", tab_label="Productivity and use",
         source_url="https://www.bls.gov/productivity/"),
    dict(id="ov-software-postings", file="software-job-postings", tab="jobs", tab_label="Jobs",
         source_url="https://github.com/hiring-lab/job_postings_tracker"),
]


def build() -> dict:
    prev = {}
    pf = REPO / OUT
    if pf.exists():
        try:
            prev = {r["id"]: r for r in json.loads(pf.read_text()).get("rows", [])}
        except Exception:                            # noqa: BLE001
            prev = {}
    rows, warnings = [], []
    for ids, fn in _plan({}):
        try:
            got = fn()
            got = [] if got is None else got if isinstance(got, list) else [got]
            rows += [read_by_rule(r) for r in got]
        except Exception as e:                       # noqa: BLE001 — carried forward and reported
            carried = [prev[i] for i in ids if i in prev and "bases" in prev[i]]   # a file from before the two bases cannot stand in
            if len(carried) != len(ids) or not ids:
                if ids:
                    raise RuntimeError(f"{'/'.join(ids)}: {e} — and no earlier file to carry the row from") from e
                continue
            for r in carried:
                r = dict(r)
                r["carried"] = True
                rows.append(r)
            warnings.append(f"{', '.join(ids)}: tonight’s fetch failed ({str(e)[:160]}); the row is carried from the last build.")
    if len(rows) < 6:
        raise RuntimeError(f"only {len(rows)} rows built")
    have = {r["id"] for r in rows}
    charts = []
    for c in KEY_CHARTS:
        if "file" in c:
            ok = (REPO / "data" / f"{c['file']}.json").exists()
        elif "row" in c:
            ok = c["row"] in have
        else:
            node = _part_file(c["part"] + ".json")
            for key in c["path"]:
                node = node.get(key) if isinstance(node, dict) else None
            ok = isinstance(node, dict) and bool(node.get("data"))
        if ok:
            charts.append(c)
    return dict(
        meta=dict(
            built=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            as_of=max(r["date"] for r in rows),
            record_start=RECORD_START, base_default=BASES[0], base_year=BASE_YEAR, ref=REF, ref_label=REF_LABEL,
            bases=RULES, rank_min=dict(changes=MIN_CHANGES, apart=MIN_APART),
            warnings=warnings, checks=list(TREND_CHECK)),
        rows=rows, charts=charts)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--print", action="store_true", dest="show", help="print a summary and write nothing")
    ap.add_argument("--also", action="append", default=[], help="write a second copy here (the site's fallback)")
    a = ap.parse_args()
    out = build()
    for r in out["rows"]:
        print(f"{r['id']:17s} {r['date']}  {r['latest']:9.3f}  pct {r['pct']:5.1f}  n {r['n']} from {r['record_start']}"
              + ("  CARRIED" if r.get("carried") else ""))
        for base in BASES:
            b = r["bases"][base]
            o = b.get("over", {})
            print(f"    {base}: {b['kind']:7s} {b['ref_from']}..{b['ref_to']} = {b['ref_value']:9.3f}  change {b['change']:+8.3f}  "
                  f"pct_change {b['pct_change']} of {b['n_spans']} (span {b['span']} {b['span_unit']})"
                  + (f"  latest {o['latest']}" if o else "") + (f"  [{b['caveat'][:60]}…]" if b["caveat"] else ""))
    for w in out["meta"]["warnings"]:
        print("WARNING:", w)
    for c in out["meta"]["checks"]:
        print("CHECK:", c)
    if a.show:
        return
    text = json.dumps(out, ensure_ascii=False, separators=(",", ":")) + "\n"
    for f in [REPO / OUT] + [Path(p) for p in a.also]:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        print("wrote", f, len(text), "bytes")
    if out["meta"]["warnings"]:
        sys.exit(1)                                  # the file is written; the run reports red


if __name__ == "__main__":
    main()
