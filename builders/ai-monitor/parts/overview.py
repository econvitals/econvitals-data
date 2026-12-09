#!/usr/bin/env python3
"""AI Monitor — the Overview tab's data: the "where AI shows up" board.

    OUT = "lab/ai-monitor/overview.json"
    build() -> dict          (raises when a row cannot be built and there is no earlier file to carry)

    python builders/ai-monitor/parts/overview.py            # build and write OUT in this repo
    python builders/ai-monitor/parts/overview.py --print    # build, print a summary, write nothing
    python builders/ai-monitor/parts/overview.py --also /path/to/site/lab/ai-monitor/overview.json

One row for each link in the chain from the technology to the economy. EVERY row is read by the
same rule (RULE below, shown under the board): the latest published reading, its change since
November 2022, and the share of the row's own readings since January 1990 (or since the series
began, if later) that were at or below the latest one. There is no overall score and nothing here
is hand-entered: every number is a fetch from the publisher or one of this repo's chart files
(`data/<slug>.json`, kept current by the chartbook's own jobs).

Where each row comes from
    use            Census BTOS, National.xlsx (keyless download)
    investment     BEA NIPA Table 5.3.5 over Table 1.1.5 (BEA API; needs BEA_API_KEY)
    data centers   chart file office-data-center-construction (Census C30) over BEA GDP
    imports        chart file data-center-imports-monthly (Census/BEA) over BEA GDP
    stocks         chart file us-stock-market-value-gdp (Federal Reserve Z.1 over BEA GDP)
    seven firms    lab/ai-monitor/markets.json `seven.share`, if the Markets part has built it (left out if not)
    electricity    BLS CPI flat files (download.bls.gov; never api.bls.gov)
    productivity   BLS productivity flat file (download.bls.gov)
    unemployment   chart files unemployment-rate-10yr-ma (history) + unemployment-rate (latest)
    jobs vs trend  tools/trend-gaps/industries.json (this repo; the Industries data file)
    survey rows    lab/ai-monitor/jobs.json `charts.recent_grad_gap` and `charts.share_losing`, if the Jobs part has built it

A source that fails tonight: the row is carried forward from the file already published and
`meta.warnings` says so; with no earlier file the build raises. Standard library only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import math
import os
import re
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

RULE = ("Every row is read the same way: the latest published reading; its change since "
        "November 2022, the month ChatGPT was released (for a quarterly series, the fourth quarter "
        "of 2022; for a series that began later, since its first reading); and where the latest "
        "reading stands in the row’s own record — the share of its readings since January 1990, "
        "or since the series began, that were at or below it.")
RULE_REF = ("Compared with November 2022, the shading is the share of all changes over the same "
            "length of time in the row’s record that were at or below the change since then.")

BTOS_URL = "https://www.census.gov/hfp/btos/downloads/National.xlsx"
BLS = "https://download.bls.gov/pub/time.series/"
BEA_API = "https://apps.bea.gov/api/data/"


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
        if smp and re.fullmatch(r"\d{6}(\.0)?", str(smp)) and r.get("H"):
            dates[str(int(float(smp)))] = excel_date(r["H"]).isoformat()      # end of the reference period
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
    return dict(
        id="use", label="Firms using AI", what="Share of U.S. firms that used AI in the past two weeks",
        units="Percent of firms", unit="%", decimals=1, freq="biweekly", tab="prod", tab_label="Productivity and use",
        source="Census Bureau, Business Trends and Outlook Survey", source_url="https://www.census.gov/hfp/btos",
        note=("The survey has asked this question — AI used in any business function — since November 2025, "
              "so the record is short and the change shown is from the first reading. An earlier, narrower "
              "question (AI used to produce goods or services) is not comparable and is left out."),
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
        id="imports", label="Data-center imports", what="Imports of data-center goods (computers, computer accessories and semiconductors)",
        units="Percent of GDP", unit="%", decimals=2, freq="monthly", tab="inv", tab_label="Investment and trade",
        source="Census Bureau and Bureau of Economic Analysis, U.S. International Trade in Goods and Services",
        source_url="https://www.census.gov/foreign-trade/Press-Release/current_press_release/index.html",
        note=("Seasonally adjusted monthly imports at an annual rate, divided by GDP for the quarter; "
              "the monthly record used here begins in 2019." + (" Months of a quarter whose GDP is not yet published use the latest quarter’s GDP." if stale else "")),
        points=pts)


def row_stocks() -> dict:
    pts = col_points(chart_file("us-stock-market-value-gdp"), "all_stock")
    return dict(
        id="stocks", label="Stock-market value", what="Market value of all U.S. corporate stock",
        units="Percent of GDP", unit="%", decimals=0, freq="quarterly", tab="mkt", tab_label="Markets",
        source="Federal Reserve Board, Financial Accounts of the United States; Bureau of Economic Analysis",
        source_url="https://www.federalreserve.gov/releases/z1/",
        note="End-of-quarter market value of all U.S. corporate equities, divided by GDP. Published about ten weeks after each quarter ends.",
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
    """The seven largest AI companies' share of U.S. stock-market value: `seven.share` in the Markets
    part's markets.json (a chart-file-shaped daily series from November 30, 2022). The board reads
    the last reading of each month, so a year is twelve readings like the other monthly rows."""
    m = _part_file("markets.json")
    try:
        c = m["seven"]["share"]
        col = "share" if "share" in c["columns"] else c["columns"][0]
        last = {}
        for d, v in col_points(c, col):
            last[d[:7]] = (d, v)                     # ascending dates: the month's last reading wins
        pts = [last[k] for k in sorted(last)]
        if len(pts) < 13 or not c.get("sourceUrl"):
            return None
        return dict(
            id="seven", label="Seven AI companies", what="The seven largest AI companies’ share of U.S. stock-market value",
            units="Percent of U.S. stock-market value", unit="%", decimals=1, freq="monthly", date_fmt="day", tab="mkt", tab_label="Markets",
            source=c["source"].replace("; Econvitals calculations.", "").rstrip("."), source_url=c["sourceUrl"],
            note="The last reading of each month, from November 30, 2022. " + c.get("note", ""), points=pts)
    except Exception:                                # noqa: BLE001 — another part's file; never fatal
        return None


def survey_rows() -> list[dict]:
    """Two survey measures from the Jobs part's jobs.json (`charts.recent_grad_gap`, `charts.share_losing`)."""
    j = _part_file("jobs.json")
    out = []
    spec = [("recent_grad_gap", "gap", "jobs-grad-gap", "Recent-graduate unemployment gap",
             "Unemployment rate of recent college graduates minus the rate for all workers", "Percentage points, 12-month average", "pp", 1),
            ("share_losing", "top", "jobs-share-losing", "Exposed occupations losing jobs",
             "Share of heavily exposed occupations losing jobs", "Percent of occupations", "%", 1)]
    for key, col, rid, label, what, units, unit, dec in spec:
        try:
            c = j["charts"][key]
            pts = col_points(c, col)
            if len(pts) < 24 or not c.get("sourceUrl"):
                continue
            out.append(dict(id=rid, label=label, what=what, units=units, unit=unit, decimals=dec, freq="monthly",
                            tab="jobs", tab_label="Jobs", source=c["source"].replace("; Econvitals calculations.", "").rstrip("."),
                            source_url=c["sourceUrl"], note=c.get("note", ""), points=pts))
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
    pts = [(d, 100 * rel[d] / rel[REF]) for d in sorted(rel)]
    return dict(
        id="electricity", label="Electricity prices", what="Consumer price of electricity relative to consumer prices overall",
        units="Index, November 2022 = 100", unit="index", decimals=1, freq="monthly", tab="inv", tab_label="Investment and trade",
        source="Bureau of Labor Statistics, Consumer Price Index", source_url="https://www.bls.gov/cpi/",
        note=("The seasonally adjusted consumer price index for electricity divided by the index for all items. "
              "A reading of 105 means electricity has risen 5 percent more than prices overall since November 2022."),
        points=pts)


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
        note=("Growth over four quarters." + (f" For comparison, productivity grew {pace:.1f} percent a year from the fourth quarter of 2007 to the fourth quarter of 2019." if pace is not None else "")),
        points=pts)


def row_unemployment() -> dict:
    series = dict(col_points(chart_file("unemployment-rate-10yr-ma"), "rate"))
    series.update(dict(col_points(chart_file("unemployment-rate"), "rate")))
    return dict(
        id="unemployment", label="Unemployment rate", what="Unemployment rate, all workers 16 and older",
        units="Percent", unit="%", decimals=1, freq="monthly", tab="jobs", tab_label="Jobs",
        source="Bureau of Labor Statistics, Current Population Survey", source_url="https://www.bls.gov/cps/",
        note="Seasonally adjusted.", points=sorted(series.items()))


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


def trend_gap_rows() -> list[dict]:
    """Jobs against trend for two groups of the Industries data file, by the method of that tab's
    builder (builders/trend-gaps-industries/build.py, Panel.gap3 + post_numbers): each industry's
    log employment less a line with calendar-month effects fitted to March 2015–February 2020,
    averaged over three months, less the same gap for total private jobs, then averaged across the
    group's industries weighted by their employment over the latest twelve months."""
    d = json.loads((REPO / "tools" / "trend-gaps" / "industries.json").read_text())
    y0, m0 = int(d["first"][:4]), int(d["first"][5:7])
    T = d["months"]
    months = [f"{y0 + (m0 - 1 + i) // 12}-{(m0 - 1 + i) % 12 + 1:02d}" for i in range(T)]
    pos = {m: i for i, m in enumerate(months)}
    s, e = pos[d["post"]["fit"][0]], pos[d["post"]["fit"][1]]

    def design(i: int) -> list[float]:
        moy = int(months[i][5:7])
        return [1.0, float(i)] + [1.0 if moy == k else 0.0 for k in range(2, 13)]

    X = [design(i) for i in range(s, e + 1)]
    k = len(X[0])
    XtX = [[sum(r[a] * r[b] for r in X) for b in range(k)] for a in range(k)]
    P = _solve(XtX, [[r[a] for r in X] for a in range(k)])        # (X'X)^-1 X'   (k x n)
    D = [design(i) for i in range(T)]

    def resid(v: list[float]) -> list[float | None]:
        lg = [math.log(x) if x and x > 0 else None for x in v]
        if any(x is None for x in lg[s:e + 1]):
            return [None] * T
        beta = [sum(P[a][j] * lg[s + j] for j in range(e - s + 1)) for a in range(k)]
        return [None if lg[i] is None else lg[i] - sum(D[i][a] * beta[a] for a in range(k)) for i in range(T)]

    tot = resid(d["total"]["v"])
    ind = {x["c"]: x for x in d["ind"]}
    res = {}
    out = []
    spec = [("tech", "jobs-tech", "Computer and software jobs",
             "Jobs in the heavily AI-exposed computer and software industries, relative to their pre-pandemic trend"),
            ("gpt10", "jobs-exposed", "Jobs in AI-exposed industries",
             "Jobs in the 10 percent of industries most exposed to AI, relative to their pre-pandemic trend")]
    groups = {g["id"]: g for g in d["groups"]}
    start = s + 2
    for gid, rid, label, what in spec:
        g = groups[gid]
        for c in g["members"]:
            if c not in res:
                res[c] = resid(ind[c]["v"])
        pts = []
        for t in range(start, T):
            num = den = 0.0
            for c in g["members"]:
                v = ind[c]["v"]
                w = sum(v[t - 11:t + 1]) / 12
                r3 = [res[c][j] - tot[j] for j in (t - 2, t - 1, t) if res[c][j] is not None and tot[j] is not None]
                if len(r3) == 3 and w > 0:
                    num += w * sum(r3) / 3
                    den += w
            if den:
                pts.append((months[t] + "-01", 100 * (math.exp(num / den) - 1)))
        out.append(dict(
            id=rid, label=label, what=what, units="Percent above or below trend", unit="%", decimals=1, freq="monthly",
            tab="jobs", tab_label="Jobs", source="Bureau of Labor Statistics, Current Employment Statistics",
            source_url="https://www.bls.gov/ces/",
            note=(f"{g['desc']} {len(g['members'])} industries. Each industry’s jobs are compared with a trend fitted to March 2015 "
                  "through February 2020, as a three-month average and relative to the same gap for all private jobs; "
                  "the record begins in May 2015 and is zero on average before the pandemic by construction. "
                  "The Industries view of the Jobs tab shows every industry."),
            points=pts))
    return out


# ── the rule, applied to every row ───────────────────────────────────────────────────────────
def share_at_or_below(xs: list[float], x: float) -> float:
    return 100 * sum(1 for v in xs if v <= x + 1e-12) / len(xs)


def read_by_rule(row: dict) -> dict:
    pts = [(d, v) for d, v in row["points"] if v is not None and math.isfinite(v)]
    if len(pts) < 12:
        raise RuntimeError(f"{row['id']}: only {len(pts)} readings")
    rec = [(d, v) for d, v in pts if d >= RECORD_START]
    vals = [v for _, v in rec]
    d_last, v_last = rec[-1]
    # the reference reading: the one for November 2022 (the quarter containing it); the first if later
    ref_key = quarter_of(REF) if row["freq"] == "quarterly" else REF
    i_ref, since_first = None, False
    if row["freq"] == "biweekly":
        before = [i for i, (d, _) in enumerate(rec) if d <= "2022-11-30"]
        i_ref = before[-1] if before else None
    else:
        for i, (d, _) in enumerate(rec):
            if d[:7] == ref_key[:7]:
                i_ref = i
    if i_ref is None:
        if rec[0][0] > REF:
            i_ref, since_first = 0, True
        else:
            raise RuntimeError(f"{row['id']}: no reading for {REF_LABEL}")
    k = len(rec) - 1 - i_ref
    change = v_last - rec[i_ref][1]
    same_span = [vals[i] - vals[i - k] for i in range(k, len(vals))] if k > 0 else []
    out = {key: row[key] for key in ("id", "label", "what", "units", "unit", "decimals", "freq", "tab", "tab_label",
                                     "source", "source_url", "note")}
    if row.get("date_fmt"):
        out["date_fmt"] = row["date_fmt"]
    out.update(
        latest=round(v_last, 4), date=d_last,
        record_start=rec[0][0], n=len(rec),
        ref_value=round(rec[i_ref][1], 4), ref_date=rec[i_ref][0], since_first=since_first,
        change=round(change, 4),
        pct=round(share_at_or_below(vals, v_last), 1),
        # the change since the reference date against every change over the same span in the record;
        # null when the record holds fewer than 12 such spans (a percentile of a handful says nothing)
        pct_change=round(share_at_or_below(same_span, change), 1) if len(same_span) >= 12 else None,
        n_spans=len(same_span),
        high=round(max(vals), 4), high_date=rec[vals.index(max(vals))][0],
        low=round(min(vals), 4), low_date=rec[vals.index(min(vals))][0],
    )
    # what moved: the change from the reading before, and from a year earlier, each against the
    # row's own record of changes of that length (the share that were smaller in size)
    per_year = {"monthly": 12, "quarterly": 4, "biweekly": 26}[row["freq"]]
    moves = {}
    for name, lag in (("prev", 1), ("year", per_year)):
        if len(vals) > lag + 12:
            ch = [vals[i] - vals[i - lag] for i in range(lag, len(vals))]
            c = ch[-1]
            moves[name] = dict(change=round(c, 4), from_date=rec[-1 - lag][0], from_value=round(rec[-1 - lag][1], 4),
                               rank=round(100 * sum(1 for x in ch if abs(x) <= abs(c) + 1e-12) / len(ch), 1))
        else:
            moves[name] = None
    out["moves"] = moves
    dec = max(2, row["decimals"] + 1)
    out["chart"] = dict(
        title=row["what"], type="line", freq="monthly" if row["freq"] == "biweekly" else row["freq"],
        units=row["units"], source=row["source"] + ("." if row["id"] in ("use", "unemployment") else "; Econvitals calculations."),
        source_url=row["source_url"],
        note=row["note"], series=[dict(col="value", label=row["label"])], columns=["value"],
        data=[dict(date=d, value=round(v, dec)) for d, v in rec],
        latest=dict(value=dict(date=d_last, value=round(v_last, dec))))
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
        (["stocks"], row_stocks),
        (["seven"], row_seven),
        (["electricity"], row_electricity),
        (["productivity"], row_productivity),
        (["unemployment"], row_unemployment),
        (["jobs-tech", "jobs-exposed"], trend_gap_rows),
        ([], survey_rows),
    ]


# Charts shown under the board, each an existing chart file drawn by the tab that owns the subject.
KEY_CHARTS = [
    dict(id="ov-data-center-construction", file="office-data-center-construction-real", tab="inv", tab_label="Investment and trade",
         source_url="https://www.census.gov/construction/c30/c30index.html"),
    dict(id="ov-tech-investment", file="real-equipment-software", tab="inv", tab_label="Investment and trade",
         source_url="https://www.bea.gov/data/gdp/gross-domestic-product"),
    dict(id="ov-data-center-imports", file="data-center-imports-monthly", tab="inv", tab_label="Investment and trade",
         source_url="https://www.census.gov/foreign-trade/Press-Release/current_press_release/index.html"),
    dict(id="ov-trade-balance", file="trade-balance-data-centers-stack-since-2000", tab="inv", tab_label="Investment and trade",
         source_url="https://www.census.gov/foreign-trade/Press-Release/current_press_release/index.html"),
    dict(id="ov-stock-value", file="us-stock-market-value-gdp", tab="mkt", tab_label="Markets",
         source_url="https://www.federalreserve.gov/releases/z1/"),
    dict(id="ov-cash-flow-capex", file="hyperscaler-cash-flow-capex", tab="mkt", tab_label="Markets",
         source_url="https://www.sec.gov/edgar/search/"),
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
            carried = [prev[i] for i in ids if i in prev]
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
    charts = [c for c in KEY_CHARTS if (REPO / "data" / f"{c['file']}.json").exists()]
    return dict(
        meta=dict(
            built=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            as_of=max(r["date"] for r in rows),
            record_start=RECORD_START, ref=REF, ref_label=REF_LABEL,
            rule=RULE, rule_ref=RULE_REF, warnings=warnings),
        rows=rows, charts=charts)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--print", action="store_true", dest="show", help="print a summary and write nothing")
    ap.add_argument("--also", action="append", default=[], help="write a second copy here (the site's fallback)")
    a = ap.parse_args()
    out = build()
    for r in out["rows"]:
        print(f"{r['id']:14s} {r['date']}  {r['latest']:9.3f}  since {r['ref_date']}: {r['change']:+8.3f}  "
              f"pct {r['pct']:5.1f}  pct_change {r['pct_change']}  n {r['n']} from {r['record_start']}"
              + ("  CARRIED" if r.get("carried") else ""))
    for w in out["meta"]["warnings"]:
        print("WARNING:", w)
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
