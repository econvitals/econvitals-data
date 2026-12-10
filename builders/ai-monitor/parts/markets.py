#!/usr/bin/env python3
"""markets.py: the data behind the Markets tab of the AI Monitor (lab/ai-monitor/markets.json).

    python builders/ai-monitor/parts/markets.py            # build and write both copies' worth (this repo's file)
    python builders/ai-monitor/parts/markets.py --check    # build, print the self-checks, write nothing

Standalone: the standard library plus `requests`. One key, BEA_API_KEY, for section 5 only (never printed). Exposes OUT and build() for the
daily Action (the lead wires it in; this file never edits a workflow).

FOUR SECTIONS, each built on its own. A section whose source fails is carried forward from the published
file and named in meta.warnings; the run fails only when a section fails AND there is nothing to carry.

1. seven        Seven AI companies against the rest of the U.S. market, daily since the first trading day
                of 2019, on TWO bases (Jason, 2026-12-09: pre-COVID is the page's standard benchmark, with
                November 2022 as the option): `bases["2019"]`, the average of 2019's trading days = 100,
                and `bases["2022"]`, November 30, 2022 = 100. Each base carries its own index, the seven's
                share of market value then and now, each company's market value then and now, and the
                "extra gain" arithmetic. `daily` holds the dollar values behind both. The older keys
                (`index`, `share`, `companies`, `totals`: November 30, 2022 only, starting that day) are
                kept exactly as they were for the Overview part and for any copy of the page that
                predates the two bases. Defined exactly as Jason Furman's post of 2026-11-09 ("The AI boom's two engines") and its
                replication folder (econvitals/replication, posts/2026-11-09-ai-boom-two-engines,
                data/SOURCES.md "stock_gain.csv") define them:
                  the seven   Nvidia, Microsoft, Alphabet, Amazon, Meta, Broadcom, Oracle
                  a company's market value = shares outstanding (all classes) x the closing price of its
                      main listed class. Shares: SEC EDGAR company facts, interpolated linearly between
                      reporting dates, on a split-adjusted basis. Prices: Nasdaq's historical quotes
                      (official closes, split-adjusted, not adjusted for dividends).
                  the market  U.S. public companies net of shares issued by investment funds: Federal
                      Reserve Financial Accounts (Z.1) LM883164115 less fund-issued shares, the post's "M_alt"
                      (see z1_market for the one small difference),
                      the measure its figure 3 uses. Z.1 is quarterly, so between quarter ends the total
                      moves with the closing price of the Vanguard Total Stock Market ETF (VTI), bent
                      smoothly so it lands on each published quarter end; after the last published
                      quarter it moves with VTI alone (as the post extends it).
                  the rest    the market less the seven.
                Self-check: the seven's market values are compared with the values the post published
                (POST_CHECK below, from the replication folder's data/stock_gain.csv); the run fails if
                the seven together differ by more than 3 percent on any of those dates.
2. financing    Five companies' capital spending, operating cash flow and debt by calendar quarter from
                SEC EDGAR's company-facts API: Microsoft, Alphabet, Amazon, Meta, Oracle. Cash-flow facts
                are cumulative within the fiscal year and are differenced into single quarters; a fiscal
                quarter is filed under the calendar quarter holding its last day (Microsoft's June year
                lines up exactly; Oracle's quarters end a month before the others'). The code is the
                Risk Monitor's (site repo tools/risk-monitor/sources/economy_government.py), carried here
                so this part stands alone.
3. revenue      Epoch AI's open "AI companies" data (CC BY): reported annualized revenue of the model
                companies, each with the source Epoch cites.
4. predictions  The AI contracts already in this repo's data/predictions-spotlight.json.
5. stock_value  The market value of all U.S. corporate stock as a percent of GDP, quarterly since 1990: the
                Federal Reserve's Financial Accounts (the same zip of the current Z.1 release that section 1
                reads) over the Bureau of Economic Analysis's nominal GDP (NIPA Table 1.1.5, its API). A
                chart-file-shaped object, drawn on the Markets tab and as one of the Overview's key charts
                (the tab's KEY['stock-value']). Until 2026-12-10 the Overview part built this series as its
                `stocks` row; it was moved here unchanged when that part was retired, and checked against
                the last file that part published, quarter by quarter. This is the one section that needs
                a key: BEA_API_KEY, from the environment or, on a Mac, ~/.config/macro-dashboard/.env.
                Without it the section is carried forward and the reason is in meta.warnings.
"""
from __future__ import annotations

import bisect
import csv
import datetime as dt
import io
import json
import os
import re
import sys
import time
import zipfile
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent.parent                      # builders/ai-monitor/parts -> repo root
OUT = "lab/ai-monitor/markets.json"
UA = "Econvitals/1.0 (+https://econvitals.org; feedback@econvitals.org)"   # the SEC requires a contact
BROWSER_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36"
BASE = "2022-11-30"                                   # the day ChatGPT was released
START = "2019-01-02"                                  # the first trading day of 2019: the daily series begins here
PRICES_FROM = "2018-12-01"                            # a month of margin, so the market total has its 2018 Q4 anchor


def http_get(url: str, *, headers: dict | None = None, timeout: float = 90, retries: int = 2) -> bytes:
    h = {"User-Agent": UA, "Accept": "*/*"}
    h.update(headers or {})
    last = None
    for attempt in range(retries + 1):
        try:
            r = requests.get(url, headers=h, timeout=timeout)
            if r.status_code == 200 and r.content:
                return r.content
            last = f"HTTP {r.status_code}"
        except requests.RequestException as e:
            last = f"{type(e).__name__}: {e}"
        if attempt < retries:
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"could not fetch {url}: {last}")


# ═══ SEC EDGAR company facts ═════════════════════════════════════════════════════════════════════════
SEC_FACTS = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
SEC_PAGE = "https://www.sec.gov/edgar/browse/?CIK={cik}"
_FACTS: dict = {}


def sec_facts(cik: int) -> dict:
    if cik not in _FACTS:
        j = json.loads(http_get(SEC_FACTS.format(cik=cik), timeout=120))
        if "facts" not in j or "us-gaap" not in j["facts"]:
            raise RuntimeError(f"SEC company facts for CIK {cik}: no us-gaap facts")
        _FACTS[cik] = j
        time.sleep(0.4)                                # the SEC allows 10 requests a second; stay far below
    return _FACTS[cik]


# ═══ 1. Seven companies against the rest ═════════════════════════════════════════════════════════════
# shares: ("dei", tag) the cover-page count, all classes | ("gaap", tag) a balance-sheet count |
#         ("wavg", tag) the quarter's weighted-average basic shares, dated mid-quarter (Meta tags its
#         cover-page and balance-sheet counts by share class only, which the company-facts API drops).
SEVEN = {
    "NVDA": {"name": "Nvidia", "cik": 1045810, "shares": ("dei", "EntityCommonStockSharesOutstanding")},
    "MSFT": {"name": "Microsoft", "cik": 789019, "shares": ("dei", "EntityCommonStockSharesOutstanding")},
    "GOOGL": {"name": "Alphabet", "cik": 1652044, "shares": ("gaap", "CommonStockSharesOutstanding")},
    "AMZN": {"name": "Amazon", "cik": 1018724, "shares": ("dei", "EntityCommonStockSharesOutstanding")},
    "META": {"name": "Meta", "cik": 1326801, "shares": ("wavg", "WeightedAverageNumberOfSharesOutstandingBasic")},
    "AVGO": {"name": "Broadcom", "cik": 1730168, "shares": ("dei", "EntityCommonStockSharesOutstanding")},
    "ORCL": {"name": "Oracle", "cik": 1341439, "shares": ("dei", "EntityCommonStockSharesOutstanding")},
}
# Stock splits since 2018: Nasdaq's closes are already split-adjusted, so a share count from before
# the split is multiplied by the ratio. "Before" is by the count's own date for a cover-page count
# (reported once, as of a day just ahead of the filing) and by the FILING date for a balance-sheet
# count, because a later filing restates earlier balance sheets on the new basis and the filing made
# last wins (Alphabet's December 31, 2021 count is the one its 2022 annual report restated).
# A jump in a share count that is not listed here stops the run.
SPLITS = {"NVDA": [("2021-07-20", 4.0), ("2024-06-10", 10.0)], "AVGO": [("2024-07-15", 10.0)],
          "AMZN": [("2022-06-06", 20.0)], "GOOGL": [("2022-07-18", 20.0)]}
# The seven's market values as published with the post (replication data/stock_gain.csv), $ billions.
POST_CHECK = {
    "2022-11-30": {"NVDA": 416.6, "MSFT": 1900.7, "GOOGL": 1301.2, "AMZN": 986.8, "META": 310.3, "AVGO": 230.2, "ORCL": 223.9, "M": 42649.7},
    "2026-06-30": {"NVDA": 4832.8, "MSFT": 2770.1, "GOOGL": 4363.4, "AMZN": 2569.1, "META": 1433.6, "AVGO": 1799.3, "ORCL": 426.5, "M": 77011.6},
    "2026-09-30": {"NVDA": 5504.0, "MSFT": 3808.8, "GOOGL": 4225.4, "AMZN": 2692.6, "META": 1852.5, "AVGO": 1676.5, "ORCL": 415.2, "M": 77885.7},
    "2026-11-05": {"NVDA": 4393.2, "MSFT": 3993.1, "GOOGL": 3478.1, "AMZN": 2819.3, "META": 1552.1, "AVGO": 1396.0, "ORCL": 348.3, "M": 75121.9},
}
NASDAQ_API = "https://api.nasdaq.com/api/quote/{sym}/historical?assetclass={cls}&fromdate={a}&todate={b}&limit=9999"
NASDAQ_PAGE = "https://www.nasdaq.com/market-activity/stocks/{sym}/historical"
Z1_ZIP = "https://www.federalreserve.gov/releases/z1/current/z1_csv_files.zip"
Z1_PAGE = "https://www.federalreserve.gov/releases/z1/"


def _covers(out: dict, what: str) -> dict:
    """A price history is usable only if it reaches back to the start of 2019 and is not thin."""
    if not out or min(out) > START or len(out) < 1900:
        raise RuntimeError(f"{what}: {len(out)} days from {min(out) if out else 'nothing'}; the series needs every trading day since {START}")
    return out


def nasdaq_closes(sym: str, cls: str = "stocks", start: str = PRICES_FROM) -> dict:
    """{ISO day: close} from Nasdaq's historical quotes (split-adjusted, not dividend-adjusted)."""
    url = NASDAQ_API.format(sym=sym, cls=cls, a=start, b=dt.date.today().isoformat())
    j = json.loads(http_get(url, headers={"User-Agent": BROWSER_UA, "Accept": "application/json"}, timeout=60))
    rows = ((j.get("data") or {}).get("tradesTable") or {}).get("rows") or []
    out = {}
    for r in rows:
        m, d, y = r["date"].split("/")
        try:
            out[f"{y}-{m}-{d}"] = float(r["close"].replace("$", "").replace(",", ""))
        except ValueError:
            continue
    return _covers(out, f"Nasdaq historical quotes for {sym}")


def yahoo_closes(sym: str) -> dict:
    """The failure-only second rung: Yahoo's chart file (closes adjusted for splits, not dividends)."""
    p1 = int(dt.datetime.fromisoformat(PRICES_FROM).replace(tzinfo=dt.timezone.utc).timestamp())
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?period1={p1}&period2={int(time.time()) + 86400}&interval=1d"
    # Yahoo answers HTTP 429 to the long browser User-Agent Nasdaq needs (seen 2026-12-08, from a Mac);
    # it accepts the plain Econvitals one http_get sends by default.
    r = json.loads(http_get(url))["chart"]["result"][0]
    out = {}
    for t, c in zip(r["timestamp"], r["indicators"]["quote"][0]["close"]):
        if c is not None:
            out[dt.datetime.fromtimestamp(t, dt.timezone.utc).date().isoformat()] = float(c)
    # While the market is open the last row is the price so far today, not a close: leave it out.
    end = ((r.get("meta") or {}).get("currentTradingPeriod") or {}).get("regular", {}).get("end")
    if end and time.time() < end:
        out.pop(dt.datetime.fromtimestamp(end, dt.timezone.utc).date().isoformat(), None)
    return _covers(out, f"Yahoo chart for {sym}")


_NASDAQ_FAILED: list = []      # set by the first failure: the rest of this run goes straight to the second source


def closes(sym: str, cls: str, warnings: list) -> dict:
    # Nasdaq's service can HANG on a data-center address rather than refuse it: three tries of 60
    # seconds for each of eight tickers would be 25 minutes. After one failure it is not asked again.
    try:
        if _NASDAQ_FAILED:
            raise RuntimeError(_NASDAQ_FAILED[0])
        return nasdaq_closes(sym, cls)
    except Exception as e:                              # noqa: BLE001
        if not _NASDAQ_FAILED:
            _NASDAQ_FAILED.append(f"not asked again after failing for {sym}")
        out = yahoo_closes(sym)
        warnings.append(f"prices for {sym}: Nasdaq failed ({e}); the second source was used")
        return out


def share_points(tk: str) -> list:
    """[(ISO day, shares on a split-adjusted basis)], ascending, from the SEC's company facts."""
    cfg = SEVEN[tk]
    kind, tag = cfg["shares"]
    facts = sec_facts(cfg["cik"])["facts"]
    rows = facts["dei" if kind == "dei" else "us-gaap"].get(tag, {}).get("units", {}).get("shares", [])
    pts: dict = {}
    for r in sorted(rows, key=lambda r: (r.get("filed", ""), r.get("accn", ""))):       # filed last wins
        if kind == "wavg":
            if not r.get("start"):
                continue
            a, b = dt.date.fromisoformat(r["start"]), dt.date.fromisoformat(r["end"])
            if not 80 <= (b - a).days <= 100:
                continue
            day = (a + (b - a) / 2).isoformat()
        else:
            if r.get("start"):
                continue
            day = r["end"]
        if day >= "2018-06-01" and r["val"]:      # two reporting dates ahead of the first day of the series
            pts[day] = (float(r["val"]), day if kind != "gaap" else r.get("filed") or day)
    out = []
    for day in sorted(pts):
        v, basis_day = pts[day]
        for when, ratio in SPLITS.get(tk, []):
            if basis_day < when:
                v *= ratio
        out.append((day, v))
    if len(out) < 8:
        raise RuntimeError(f"{tk}: only {len(out)} share counts in SEC company facts ({tag})")
    for (d0, v0), (d1, v1) in zip(out, out[1:]):
        if not 0.7 < v1 / v0 < 1.4:
            raise RuntimeError(f"{tk}: share count jumps {v0:.3g} -> {v1:.3g} between {d0} and {d1}: an unlisted split?")
    if (dt.date.today() - dt.date.fromisoformat(out[-1][0])).days > 250:
        raise RuntimeError(f"{tk}: latest share count is {out[-1][0]}")
    return out


def interp(pts: list, day: str) -> float:
    """Linear between the points on either side; flat before the first and after the last."""
    if day <= pts[0][0]:
        return pts[0][1]
    if day >= pts[-1][0]:
        return pts[-1][1]
    for (d0, v0), (d1, v1) in zip(pts, pts[1:]):
        if d0 <= day <= d1:
            a, b, x = (dt.date.fromisoformat(s) for s in (d0, d1, day))
            return v0 + (v1 - v0) * (x - a).days / max((b - a).days, 1)
    return pts[-1][1]


_Z1: dict = {}


def z1_zip() -> zipfile.ZipFile:
    """The Board's zip of CSVs for its current Z.1 release, downloaded once a run (sections 1 and 5 read it)."""
    if "zip" not in _Z1:
        _Z1["zip"] = http_get(Z1_ZIP, timeout=240)
    return zipfile.ZipFile(io.BytesIO(_Z1["zip"]))


def z1_market() -> list:
    """[(quarter-end ISO day, $ billions)]: U.S. public companies' equity (LM883164115) less shares
    issued by closed-end funds (LM554090005) and exchange-traded funds (LM564090005), from table F51_1_s
    of the Board's zip of CSVs for the current release. The post subtracts LM693164105, a slightly wider
    total of fund-issued shares that is in no table of the zip (2026 Q2: $16.6 trillion against $16.0
    trillion here), so this market total runs under 1 percent above the post's; the self-check allows it."""
    z = z1_zip()
    rows = [r for r in csv.reader(io.StringIO(z.read("csv/F51_1_s.csv").decode("utf-8", "replace"))) if r]
    head = [h.strip().strip('"') for h in rows[0]]
    codes = ["LM883164115.Q", "LM554090005.Q", "LM564090005.Q"]
    missing = [c for c in codes if c not in head]
    if missing:
        raise RuntimeError(f"Z.1 zip, table F51_1_s: series not found: {missing}")
    j = [head.index(c) for c in codes]
    out = []
    for r in rows[1:]:
        m = re.fullmatch(r"(\d{4}):Q([1-4])", r[0].strip())
        if not m:
            continue
        try:
            pub, cef, etf = (float(r[k]) for k in j)
        except (ValueError, IndexError):
            continue
        y, q = int(m.group(1)), int(m.group(2))
        end = dt.date(y + (q == 4), (3 * q) % 12 + 1, 1) - dt.timedelta(days=1)
        if end.isoformat() >= "2018-12-31":
            out.append((end.isoformat(), (pub - cef - etf) / 1e3))
    if len(out) < 20 or out[0][0] != "2018-12-31":
        raise RuntimeError(f"Z.1: {len(out)} quarters of market value from {out[0][0] if out else 'nothing'}; needed from 2018 Q4")
    return out


def daily_market(z1: list, vti: dict, days: list) -> dict:
    """{day: $ billions}. On each published quarter end the Z.1 value; between two of them the earlier
    value times VTI's change, bent by a constant daily factor so it lands on the later one; after the
    last one, the last value times VTI's change."""
    vdays = sorted(vti)
    pos = {d: i for i, d in enumerate(vdays)}

    def on_or_before(day):
        i = bisect.bisect_right(vdays, day)
        if not i:
            raise RuntimeError(f"no VTI close on or before {day}")
        return vdays[i - 1]

    anchors = [(on_or_before(d), v) for d, v in z1 if d >= vdays[0]]
    adays = [a[0] for a in anchors]
    out = {}
    for day in days:
        i = bisect.bisect_right(adays, day)
        if not i:
            raise RuntimeError(f"no Z.1 quarter end on or before {day}")
        d0, m0 = anchors[i - 1]
        val = m0 * vti[day] / vti[d0]
        if i < len(anchors):
            d1, m1 = anchors[i]
            k = (m1 / m0) / (vti[d1] / vti[d0])
            val *= k ** ((pos[day] - pos[d0]) / max(pos[d1] - pos[d0], 1))
        out[day] = val
    return out


def build_seven(warnings: list) -> dict:
    px = {tk: closes(tk, "stocks", warnings) for tk in SEVEN}
    vti = closes("VTI", "etf", warnings)
    shares = {tk: share_points(tk) for tk in SEVEN}
    z1 = z1_market()
    all_days = sorted(d for d in vti if d >= START and all(d in px[tk] for tk in SEVEN))
    if not all_days or all_days[0] != START or BASE not in all_days:
        raise RuntimeError(f"daily series does not start on {START} or has no {BASE} (starts {all_days[:1]})")
    y2019 = [d for d in all_days if d[:4] == "2019"]
    if len(y2019) != 252:
        raise RuntimeError(f"2019 has {len(y2019)} trading days in the series, not 252")
    days = [d for d in all_days if d >= BASE]             # the November 30, 2022 series, as first published
    mkt = daily_market(z1, vti, all_days)
    mv = {tk: {d: interp(shares[tk], d) * px[tk][d] / 1e9 for d in all_days} for tk in SEVEN}
    s7 = {d: sum(mv[tk][d] for tk in SEVEN) for d in all_days}
    rest = {d: mkt[d] - s7[d] for d in all_days}
    if min(rest.values()) <= 0 or min(s7.values()) <= 0:
        raise RuntimeError("a market value is not positive")

    checks = []
    for day, ref in POST_CHECK.items():
        if day not in s7:
            raise RuntimeError(f"self-check: {day} is not a trading day in the series")
        ref7 = sum(v for k, v in ref.items() if k != "M")
        row = {"date": day, "seven": round(s7[day], 1), "seven_post": round(ref7, 1),
               "market": round(mkt[day], 1), "market_post": ref["M"],
               "worst_company": max(((tk, mv[tk][day] / ref[tk] - 1) for tk in SEVEN), key=lambda x: abs(x[1]))}
        row["worst_company"] = [row["worst_company"][0], round(100 * row["worst_company"][1], 2)]
        checks.append(row)
        if abs(s7[day] / ref7 - 1) > 0.03:
            raise RuntimeError(f"self-check: the seven on {day} are ${s7[day]:,.0f}bn against ${ref7:,.0f}bn published with the post")
        if abs(mkt[day] / ref["M"] - 1) > 0.05 and day <= z1[-1][0]:
            raise RuntimeError(f"self-check: the market on {day} is ${mkt[day]:,.0f}bn against ${ref['M']:,.0f}bn published with the post")

    b7, br = s7[BASE], rest[BASE]
    data = [{"date": d, "seven": round(100 * s7[d] / b7, 1), "rest": round(100 * rest[d] / br, 1)} for d in days]
    share = [{"date": d, "share": round(100 * s7[d] / mkt[d], 2)} for d in days]
    last = days[-1]
    gain = s7[last] - b7 * rest[last] / br
    z1_last = z1[-1][0]
    src = ("Securities and Exchange Commission (shares outstanding); Nasdaq (closing prices); Federal Reserve, "
           "Financial Accounts of the United States (market total); Econvitals calculations.")
    note_m = (f"The seven are Nvidia, Microsoft, Alphabet, Amazon, Meta, Broadcom and Oracle. Market value is shares "
              f"outstanding times the closing price, so it reflects share issuance and buybacks as well as prices, and "
              f"leaves out dividends. The market is U.S. public companies net of shares issued by investment funds, from "
              f"the Federal Reserve’s Financial Accounts through {_qlabel(z1_last)}; between and after the Federal "
              f"Reserve’s quarter ends it moves with the price of a total-market index fund.")
    companies = [{"ticker": tk, "name": SEVEN[tk]["name"], "mv_base": round(mv[tk][BASE], 1), "mv": round(mv[tk][last], 1),
                  "index": round(100 * mv[tk][last] / mv[tk][BASE], 1),
                  "shares_asof": shares[tk][-1][0], "url": SEC_PAGE.format(cik=SEVEN[tk]["cik"])} for tk in SEVEN]

    # The two bases. "2019" is the average of 2019's 252 trading days; "2022" is the single day BASE.
    def mean(series, over):
        return sum(series[d] for d in over) / len(over)

    def one_base(key, over):
        c7, cm, cr = mean(s7, over), mean(mkt, over), mean(rest, over)
        kept = c7 * rest[last] / cr                       # the seven, had they only kept pace with the rest
        return {
            "key": key, "from": over[0], "to": over[-1], "days": len(over),
            "index": {"seven": [round(100 * s7[d] / c7, 1) for d in all_days],
                      "rest": [round(100 * rest[d] / cr, 1) for d in all_days]},
            "companies": [{"ticker": tk, "name": SEVEN[tk]["name"], "mv_base": round(mean(mv[tk], over), 1),
                           "mv": round(mv[tk][last], 1), "index": round(100 * mv[tk][last] / mean(mv[tk], over), 1)}
                          for tk in SEVEN],
            "totals": {"seven_base": round(c7, 1), "seven": round(s7[last], 1), "market_base": round(cm, 1),
                       "market": round(mkt[last], 1), "rest_base": round(cr, 1), "rest": round(rest[last], 1),
                       "share_base": round(100 * c7 / cm, 2), "share": round(100 * s7[last] / mkt[last], 2),
                       "index_seven": round(100 * s7[last] / c7, 1), "index_rest": round(100 * rest[last] / cr, 1),
                       "kept_pace": round(kept, 1), "extra_gain": round(s7[last] - kept, 1)},
        }

    bases = {"2019": one_base("2019", y2019), "2022": one_base("2022", [BASE])}
    b22 = bases["2022"]
    i0 = all_days.index(BASE)
    if (b22["index"]["seven"][i0:] != [r["seven"] for r in data] or b22["index"]["rest"][i0:] != [r["rest"] for r in data]
            or b22["totals"]["extra_gain"] != round(gain, 1) or b22["totals"]["share_base"] != share[0]["share"]):
        raise RuntimeError("the November 30, 2022 base does not agree with the series first published")
    daily = {"dates": all_days,
             "seven": [round(s7[d], 1) for d in all_days], "rest": [round(rest[d], 1) for d in all_days],
             "market": [round(mkt[d], 1) for d in all_days],
             "share": [round(100 * s7[d] / mkt[d], 2) for d in all_days]}
    return {
        "as_of": last, "base": BASE, "start": START, "z1_through": z1_last,
        "daily": daily, "bases": bases,
        "index": {
            "slug": "aim-seven-vs-rest", "title": "Seven AI Companies and the Rest of the U.S. Stock Market",
            "type": "line", "freq": "daily", "start_date": BASE, "units": "Market value, November 30, 2022 = 100",
            "source": src, "sourceUrl": "https://www.sec.gov/search-filings", "note": note_m, "date_col": "date",
            "series": [{"col": "seven", "label": "Seven AI companies", "style": "solid"},
                       {"col": "rest", "label": "Rest of the market", "style": "solid"}],
            "columns": ["seven", "rest"], "data": data,
            "latest": {"seven": {"date": last, "value": data[-1]["seven"]}, "rest": {"date": last, "value": data[-1]["rest"]}},
        },
        "share": {
            "slug": "aim-seven-share", "title": "Seven AI Companies’ Share of U.S. Stock Market Value",
            "type": "line", "freq": "daily", "start_date": BASE, "units": "Percent of the market value of U.S. public companies",
            "source": src, "sourceUrl": Z1_PAGE, "note": note_m, "date_col": "date",
            "series": [{"col": "share", "label": "Seven AI companies", "style": "solid"}],
            "columns": ["share"], "data": share,
            "latest": {"share": {"date": last, "value": share[-1]["share"]}},
        },
        "companies": companies,
        "totals": {"seven_base": round(b7, 1), "seven": round(s7[last], 1), "market_base": round(mkt[BASE], 1),
                   "market": round(mkt[last], 1), "rest_base": round(br, 1), "rest": round(rest[last], 1),
                   "share_base": share[0]["share"], "share": share[-1]["share"], "extra_gain": round(gain, 1)},
        "checks": checks,
        "sources": [
            {"name": "Securities and Exchange Commission, EDGAR company filings", "url": "https://www.sec.gov/search-filings"},
            {"name": "Nasdaq, historical quotes", "url": NASDAQ_PAGE.format(sym="nvda")},
            {"name": "Federal Reserve, Financial Accounts of the United States (Z.1)", "url": Z1_PAGE},
        ],
    }


def _qlabel(day: str) -> str:
    d = dt.date.fromisoformat(day)
    return f"{d.year} Q{(d.month - 1) // 3 + 1}"


# ═══ 2. How the spending is financed (the Risk Monitor's EDGAR code, carried) ════════════════════════
FIVE = {
    "MSFT": {"cik": 789019, "name": "Microsoft", "fy_end": "June 30",
             "capex": ["PaymentsToAcquirePropertyPlantAndEquipment"],
             "debt": [{"alts": [["LongTermDebt"], ["LongTermDebtCurrent", "LongTermDebtNoncurrent"]]},
                      {"alts": [["CommercialPaper"], ["ShortTermBorrowings"]], "zero_ok": True}]},
    "GOOGL": {"cik": 1652044, "name": "Alphabet", "fy_end": "December 31",
              "capex": ["PaymentsToAcquirePropertyPlantAndEquipment"],
              "debt": [{"alts": [["LongTermDebtNoncurrent"], ["LongTermDebtAndCapitalLeaseObligations"]]},
                       {"alts": [["LongTermDebtCurrent"]], "zero_ok": True},
                       {"alts": [["CommercialPaper"]], "zero_ok": True}]},
    "AMZN": {"cik": 1018724, "name": "Amazon", "fy_end": "December 31",
             "capex": ["PaymentsToAcquireProductiveAssets",
                       ("PaymentsForProceedsFromProductiveAssets", "2017-01-01", "2017-12-31"),
                       "PaymentsToAcquirePropertyPlantAndEquipment"],
             "debt": [{"alts": [["LongTermDebt"], ["LongTermDebtCurrent", "LongTermDebtNoncurrent"]]},
                      {"alts": [["ShortTermBorrowings"]], "zero_ok": True}]},
    "META": {"cik": 1326801, "name": "Meta", "fy_end": "December 31",
             "capex": ["PaymentsToAcquirePropertyPlantAndEquipment"],
             "debt": [{"alts": [["LongTermDebtNoncurrent", "LongTermDebtCurrent"], ["LongTermDebt"], ["LongTermDebtNoncurrent"]],
                       "zero_ok": True}]},
    "ORCL": {"cik": 1341439, "name": "Oracle", "fy_end": "May 31",
             "capex": ["PaymentsToAcquirePropertyPlantAndEquipment"],
             "debt": [{"alts": [["LongTermNotesAndLoans"], ["LongTermNotesPayable"]]},
                      {"alts": [["NotesPayableCurrent"], ["DebtCurrent"]]}]},
}
OCF_TAGS = ["NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"]
FIN_START = "2018-01-01"


def _usd(facts, tag):
    return facts["facts"]["us-gaap"].get(tag, {}).get("units", {}).get("USD", [])


def _latest_filed(rows, key):
    out = {}
    for r in rows:
        k = key(r)
        if k not in out or (r.get("filed", ""), r.get("accn", "")) > (out[k].get("filed", ""), out[k].get("accn", "")):
            out[k] = r
    return out


def _days(a, b):
    return (dt.date.fromisoformat(b) - dt.date.fromisoformat(a)).days


def _spans(facts, tag):
    rows = [r for r in _usd(facts, tag) if r.get("start") and r.get("end")]
    return {k: float(r["val"]) for k, r in _latest_filed(rows, lambda r: (r["start"], r["end"])).items()}


def _single_quarters(spans):
    """{quarter end: value}: a three-month fact as reported, else the span ending there less the span
    from the SAME start ending a quarter earlier (six months less three, the year less nine months)."""
    out = {}
    for e in sorted({e for (_s, e) in spans}):
        direct = [v for (s, ee), v in spans.items() if ee == e and 80 <= _days(s, e) <= 100]
        if direct:
            out[e] = direct[0]
            continue
        for (s, ee), v in sorted(spans.items(), key=lambda kv: _days(kv[0][0], kv[0][1])):
            if ee != e or not 170 <= _days(s, e) <= 380:
                continue
            prior = [v2 for (s2, e2), v2 in spans.items() if s2 == s and 80 <= _days(e2, e) <= 100]
            if prior:
                out[e] = v - prior[0]
                break
    return out


def _flow_quarters(facts, tags):
    """({quarter end: value}, checks). Single quarters are derived tag by tag, never across tags.
    `checks` lists twelve-month spans whose four derived quarters do not add up to the reported year."""
    out, per_tag = {}, []
    for entry in tags:
        tag, lo, hi = (entry, None, None) if isinstance(entry, str) else entry
        sp = _spans(facts, tag)
        per_tag.append((tag, sp))
        for e, v in _single_quarters(sp).items():
            if (lo and e < lo) or (hi and e > hi) or e in out:
                continue
            out[e] = v
    checks, seen = [], set()
    for tag, sp in per_tag:
        for (s, e), v in sp.items():
            if not 350 <= _days(s, e) <= 380 or e in seen or e < FIN_START:
                continue
            qs = [q for q in out if s < q <= e]
            if len(qs) != 4:
                continue
            seen.add(e)
            tot = sum(out[q] for q in qs)
            if abs(tot - v) > max(0.01 * abs(v), 5e7):
                checks.append({"span": [s, e], "tag": tag, "reported": round(v / 1e9, 2), "sum_of_quarters": round(tot / 1e9, 2)})
    return out, checks


def _stock_at(facts, alts):
    by_tag = {}
    for alt in alts:
        for tag in alt:
            if tag not in by_tag:
                rows = [r for r in _usd(facts, tag) if not r.get("start") and r.get("end")]
                by_tag[tag] = {k: float(r["val"]) for k, r in _latest_filed(rows, lambda r: r["end"]).items()}
    out = {}
    for d in sorted({d for t in by_tag.values() for d in t}):
        for alt in alts:
            if all(d in by_tag[t] for t in alt):
                out[d] = sum(by_tag[t][d] for t in alt)
                break
    return out


def _calq(end: str) -> str:
    d = dt.date.fromisoformat(end)
    return f"{d.year}-{3 * ((d.month - 1) // 3) + 1:02d}-01"


def five_company(tk: str) -> dict:
    cfg = FIVE[tk]
    facts = sec_facts(cfg["cik"])
    capex, c1 = _flow_quarters(facts, cfg["capex"])
    ocf, c2 = _flow_quarters(facts, OCF_TAGS)
    parts = [(_stock_at(facts, c["alts"]), c.get("zero_ok", False)) for c in cfg["debt"]]
    rows, prev = {}, {}
    for e in sorted(e for e in capex if e >= FIN_START):
        tot, ok, carried = 0.0, True, False
        for i, (vals, zero_ok) in enumerate(parts):
            last_val, n = prev.get(i, (None, 0))
            if e in vals:
                part, n = vals[e], 0
            elif last_val is not None and n < 4 and (last_val > 0 or not zero_ok):
                part, n, carried = last_val, n + 1, True        # untagged this quarter: carried, and said so
            elif zero_ok:
                part, n = 0.0, 0
            else:
                ok, part = False, None
            prev[i] = (part, n)
            tot += part or 0.0
        rows[_calq(e)] = {"period_end": e, "capex": capex[e] / 1e9, "ocf": ocf[e] / 1e9 if e in ocf else None,
                          "debt": tot / 1e9 if ok else None, "debt_carried": carried}
    if not rows:
        raise RuntimeError(f"SEC company facts for {cfg['name']}: no capital-spending quarters")
    return {"rows": rows, "checks": c1 + c2}


def build_financing(warnings: list) -> dict:
    comps = {tk: five_company(tk) for tk in FIVE}
    for tk, c in comps.items():
        for chk in c["checks"]:
            warnings.append(f"financing: {FIVE[tk]['name']} quarters do not add up to the reported year {chk}")
    qs = sorted(set.intersection(*[{q for q, r in c["rows"].items() if r["ocf"] is not None} for c in comps.values()]))
    # keep the unbroken run of quarters that ends with the latest one
    run = [qs[-1]]
    for q in reversed(qs[:-1]):
        d = dt.date.fromisoformat(run[0])
        prev_q = dt.date(d.year - (d.month == 1), (d.month - 4) % 12 + 1, 1).isoformat()
        if q != prev_q:
            break
        run.insert(0, q)
    qs = run
    if len(qs) < 12:
        raise RuntimeError(f"financing: only {len(qs)} quarters in which all five have reported")
    newest = max(q for c in comps.values() for q in c["rows"])
    data, debt_data = [], []
    for q in qs:
        cap = sum(comps[tk]["rows"][q]["capex"] for tk in FIVE)
        ocf = sum(comps[tk]["rows"][q]["ocf"] for tk in FIVE)
        data.append({"date": q, "capex": round(cap, 2), "ocf": round(ocf, 2), "gap": round(ocf - cap, 2),
                     "capex_share": round(100 * cap / ocf, 1)})
        debts = [comps[tk]["rows"][q]["debt"] for tk in FIVE]
        if all(d is not None for d in debts):
            debt_data.append({"date": q, "debt": round(sum(debts), 1),
                              **{tk.lower(): round(comps[tk]["rows"][q]["debt"], 1) for tk in FIVE}})
    last4 = qs[-4:]
    by_co = []
    for tk in FIVE:
        r = comps[tk]["rows"]
        by_co.append({"ticker": tk, "name": FIVE[tk]["name"], "fy_end": FIVE[tk]["fy_end"],
                      "period_end": r[qs[-1]]["period_end"],
                      "capex_q": round(r[qs[-1]]["capex"], 2), "ocf_q": round(r[qs[-1]]["ocf"], 2),
                      "capex_4q": round(sum(r[q]["capex"] for q in last4), 2),
                      "ocf_4q": round(sum(r[q]["ocf"] for q in last4), 2),
                      "capex_4q_year_ago": round(sum(r[q]["capex"] for q in qs[-8:-4]), 2),
                      "debt": None if r[qs[-1]]["debt"] is None else round(r[qs[-1]]["debt"], 1),
                      "debt_year_ago": None if r[qs[-5]]["debt"] is None else round(r[qs[-5]]["debt"], 1),
                      "debt_carried": r[qs[-1]]["debt_carried"],
                      "url": SEC_PAGE.format(cik=FIVE[tk]["cik"])})
    src = "Securities and Exchange Commission, company 10-K and 10-Q filings; Econvitals calculations."
    who = ("Microsoft, Alphabet, Amazon, Meta and Oracle together. A company’s fiscal quarter is counted in the calendar "
           "quarter that holds its last day; Oracle’s quarters end a month before the others’. ")
    out = {
        "as_of": qs[-1], "quarters": qs, "last4": last4, "newest_any": newest,
        "flows": {
            "slug": "aim-five-capex-ocf", "title": "Five AI Spenders: Capital Spending and Cash From Operations",
            "type": "line", "freq": "quarterly", "start_date": qs[0], "units": "Billions of dollars a quarter",
            "source": src, "sourceUrl": "https://www.sec.gov/search-filings", "date_col": "date",
            "note": who + "Capital spending is cash paid for property and equipment; equipment acquired under finance leases is not in it.",
            "series": [{"col": "ocf", "label": "Cash from operations", "style": "solid"},
                       {"col": "capex", "label": "Capital spending", "style": "solid"}],
            "columns": ["ocf", "capex"], "data": [{k: r[k] for k in ("date", "ocf", "capex")} for r in data],
            "latest": {"ocf": {"date": qs[-1], "value": data[-1]["ocf"]}, "capex": {"date": qs[-1], "value": data[-1]["capex"]}},
        },
        "gap": {
            "slug": "aim-five-gap", "title": "Cash From Operations Left After Capital Spending",
            "type": "bar", "freq": "quarterly", "start_date": qs[0], "units": "Billions of dollars a quarter",
            "source": src, "sourceUrl": "https://www.sec.gov/search-filings", "date_col": "date",
            "note": who + "Cash from operations minus capital spending, before dividends and share buybacks. Below zero, the spending is more than the business brings in and must be paid for from savings or borrowing.",
            "series": [{"col": "gap", "label": "Cash from operations minus capital spending", "style": "solid"}],
            "columns": ["gap"], "data": [{k: r[k] for k in ("date", "gap")} for r in data],
            "latest": {"gap": {"date": qs[-1], "value": data[-1]["gap"]}},
        },
        "share": {
            "slug": "aim-five-capex-share", "title": "Capital Spending as a Share of Cash From Operations",
            "type": "line", "freq": "quarterly", "start_date": qs[0], "units": "Percent",
            "source": src, "sourceUrl": "https://www.sec.gov/search-filings", "date_col": "date", "note": who.strip(),
            "series": [{"col": "capex_share", "label": "Five AI spenders", "style": "solid"}],
            "columns": ["capex_share"], "data": [{k: r[k] for k in ("date", "capex_share")} for r in data],
            "latest": {"capex_share": {"date": qs[-1], "value": data[-1]["capex_share"]}},
        },
        "by_company": by_co,
        "totals": {"capex_4q": round(sum(c["capex_4q"] for c in by_co), 1), "ocf_4q": round(sum(c["ocf_4q"] for c in by_co), 1),
                   "capex_4q_year_ago": round(sum(c["capex_4q_year_ago"] for c in by_co), 1)},
        "sources": [{"name": f"{FIVE[tk]['name']}, filings on SEC EDGAR", "url": SEC_PAGE.format(cik=FIVE[tk]["cik"])} for tk in FIVE],
    }
    if debt_data and debt_data[-1]["date"] == qs[-1]:
        out["debt"] = {
            "slug": "aim-five-debt", "title": "Five AI Spenders: Borrowings on the Balance Sheet",
            "type": "line", "freq": "quarterly", "start_date": debt_data[0]["date"], "units": "Billions of dollars, end of quarter",
            "source": src, "sourceUrl": "https://www.sec.gov/search-filings", "date_col": "date",
            "note": who + "Long-term debt including the part due within a year, plus commercial paper and other short-term borrowings. Lease obligations and borrowing by outside partnerships that build data centers for these companies are not in it.",
            "series": [{"col": "debt", "label": "Five AI spenders", "style": "solid"}],
            "columns": ["debt"], "data": [{k: r[k] for k in ("date", "debt")} for r in debt_data],
            "latest": {"debt": {"date": qs[-1], "value": debt_data[-1]["debt"]}},
            "by_company": debt_data,
        }
        out["totals"]["debt"] = debt_data[-1]["debt"]
        if len(debt_data) > 4:
            out["totals"]["debt_year_ago"] = debt_data[-5]["debt"]
    else:
        warnings.append("financing: debt is not tagged for all five in the latest quarter; the debt chart is left out")
    return out


# ═══ 3. Reported AI revenue (Epoch AI, CC BY) ════════════════════════════════════════════════════════
EPOCH_CSV = "https://epoch.ai/data/ai_companies_revenue_reports.csv"
EPOCH_PAGE = "https://epoch.ai/data/ai-companies"


def build_revenue(warnings: list) -> dict:
    txt = http_get(EPOCH_CSV, headers={"User-Agent": BROWSER_UA}).decode("utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(txt)))
    need = {"Company", "Date", "Annualized revenue (USD)", "Scope", "Source 1"}
    if not rows or not need <= set(rows[0]):
        raise RuntimeError(f"Epoch revenue file: columns changed ({list(rows[0]) if rows else 'empty'})")
    by: dict = {}
    for r in rows:
        try:
            v = float(r["Annualized revenue (USD)"])
            dt.date.fromisoformat(r["Date"])
        except (ValueError, TypeError):
            continue
        if (r.get("Scope") or "").strip() != "Full company" or v <= 0:
            continue
        by.setdefault(r["Company"].strip(), []).append({
            "date": r["Date"], "value": round(v / 1e9, 3), "type": (r.get("Annualized revenue type") or "").strip(),
            "confidence": (r.get("Confidence") or "").strip(), "source_type": (r.get("Source type") or "").strip(),
            "url": (r.get("Source 1") or "").strip(), "reported": (r.get("Report date") or "").strip()})
    if "OpenAI" not in by or "Anthropic" not in by:
        raise RuntimeError("Epoch revenue file: OpenAI or Anthropic missing")
    companies = []
    for name, pts in by.items():
        pts.sort(key=lambda p: (p["date"], p["reported"]))
        dedup = {p["date"]: p for p in pts}                    # the report made last for a date wins
        pts = [dedup[d] for d in sorted(dedup)]
        companies.append({"name": name, "latest": pts[-1], "points": pts})
    companies.sort(key=lambda c: -c["latest"]["value"])
    cutoff = (dt.date.today() - dt.timedelta(days=270)).isoformat()
    recent = [c for c in companies if c["latest"]["date"] >= cutoff]
    if len(recent) < len(companies):
        warnings.append("revenue: " + ", ".join(c["name"] for c in companies if c not in recent) +
                        " have no report in the last nine months and are left out of the total")
    return {
        "as_of": max(c["latest"]["date"] for c in companies),
        "companies": companies,
        "total": {"value": round(sum(c["latest"]["value"] for c in recent), 2), "names": [c["name"] for c in recent],
                  "oldest": min(c["latest"]["date"] for c in recent), "newest": max(c["latest"]["date"] for c in recent)},
        "source": "Epoch AI, “AI Companies” data (CC BY)", "sourceUrl": EPOCH_PAGE, "data_url": EPOCH_CSV,
    }


# ═══ 4. Prediction markets (already collected in this repo) ══════════════════════════════════════════
def build_predictions(warnings: list) -> dict:
    d = json.loads((REPO / "data" / "predictions-spotlight.json").read_text())
    picks = [p for p in d.get("picks", []) if p.get("bucket") == "science_ai" and isinstance(p.get("prob"), (int, float))]
    if not picks:
        raise RuntimeError("predictions-spotlight.json: no AI contracts")
    urls = {"Polymarket": "https://polymarket.com/market/{t}", "Kalshi": "https://kalshi.com/markets/{t}"}
    return {"updated": d.get("updated"),
            "picks": [{"question": p["question"], "venue": p["venue"], "prob": p["prob"], "close": p.get("close"),
                       "why": p.get("why"),
                       "url": urls.get(p["venue"], "").format(t=p["ticker"].split("-")[0].lower() if p["venue"] == "Kalshi" else p["ticker"]) or None}
                      for p in picks]}


# ═══ 5. The value of U.S. stocks relative to GDP ═════════════════════════════════════════════════════
BEA_API = "https://apps.bea.gov/api/data/"
BEA_PAGE = "https://www.bea.gov/itable/national-gdp-and-personal-income"
STOCK_FROM = "1990-01-01"                             # where the published chart has always begun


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


def gdp_nominal() -> dict:
    """{first month of the quarter: nominal GDP, $ millions at an annual rate}: BEA NIPA Table 1.1.5, the
    line named exactly "Gross domestic product" (line 1), every quarter."""
    params = {"UserID": env_key("BEA_API_KEY"), "method": "GetData", "datasetname": "NIPA", "TableName": "T10105",
              "Frequency": "Q", "Year": "ALL", "ResultFormat": "JSON"}
    last = None
    for attempt in range(3):
        try:
            r = requests.get(BEA_API, params=params, headers={"User-Agent": UA}, timeout=90)
            data = r.json()["BEAAPI"]["Results"]["Data"]
            break
        except Exception as e:                              # noqa: BLE001 — never the URL: it holds the key
            last = type(e).__name__
            time.sleep(2 * (attempt + 1))
    else:
        raise RuntimeError(f"BEA Table 1.1.5 could not be read ({last})")
    lines = sorted({int(r["LineNumber"]) for r in data if r["LineDescription"].strip().lower() == "gross domestic product"})
    if not lines:
        raise RuntimeError("BEA Table 1.1.5: no line named Gross domestic product")
    out = {}
    for r in data:
        if int(r["LineNumber"]) == lines[0]:
            y, q = r["TimePeriod"].split("Q")
            out[f"{y}-{3 * int(q) - 2:02d}-01"] = float(r["DataValue"].replace(",", ""))
    if len(out) < 200:
        raise RuntimeError(f"BEA Table 1.1.5: only {len(out)} quarters of GDP")
    return out


def z1_stock_value() -> tuple:
    """({first month of the quarter: $ millions}, the release's date): the market value of all U.S.
    corporate stock, from table F51_1_s of the current Z.1 release: equities issued by nonfinancial
    corporations (LM103164105) plus those issued by domestic financial sectors (LM793164105), less
    closed-end funds (LM554090005) and exchange-traded funds (LM564090005), whose shares are claims on
    other stock. Privately held companies are in it. A quarter with a blank cell is skipped."""
    z = z1_zip()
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


def build_stock_value(warnings: list) -> dict:
    val, released = z1_stock_value()
    gdp = gdp_nominal()
    # a quarter is in the series only when BOTH a market value and GDP exist for it (no GDP carried forward)
    pts = [(q, 100 * val[q] / gdp[q]) for q in sorted(val) if q in gdp and q >= STOCK_FROM]
    if len(pts) < 140 or pts[0][0] != STOCK_FROM:
        raise RuntimeError(f"stock value: {len(pts)} quarters from {pts[0][0] if pts else 'nothing'}; needed from {STOCK_FROM}")
    by = dict(pts)
    y2019 = [by[q] for q in ("2019-01-01", "2019-04-01", "2019-07-01", "2019-10-01") if q in by]
    if len(y2019) != 4 or "2022-10-01" not in by:
        raise RuntimeError("stock value: 2019 or 2022 Q4 is missing")
    rel = dt.date.fromisoformat(released)
    data = [{"date": d, "value": round(v, 2)} for d, v in pts]
    hi = max(pts, key=lambda x: x[1])
    return {
        "slug": "aim-stock-value-gdp", "title": "The Value of U.S. Stocks Relative to GDP",
        "type": "line", "freq": "quarterly", "start_date": STOCK_FROM, "units": "Percent of GDP",
        "source": "Federal Reserve Board, Financial Accounts of the United States; Bureau of Economic Analysis; Econvitals calculations.",
        "sourceUrl": Z1_PAGE, "source_url": Z1_PAGE,
        "note": ("End-of-quarter market value of the stock of all U.S. corporations, privately held companies included and "
                 "shares of closed-end and exchange-traded funds left out, divided by GDP. The Federal Reserve publishes "
                 "each quarter about ten weeks after it ends; this reading is from its release of "
                 f"{rel.strftime('%B')} {rel.day}, {rel.year}."),
        "date_col": "date", "series": [{"col": "value", "label": "Stock-market value", "style": "solid"}], "columns": ["value"],
        "data": data, "latest": {"value": {"date": data[-1]["date"], "value": data[-1]["value"]}},
        # the page's two benchmarks, from the unrounded readings: the average of 2019's four quarters, and 2022 Q4
        "bases": {"2019": {"level": round(sum(y2019) / 4, 4), "from": "2019-01-01", "to": "2019-10-01", "n": 4},
                  "2022": {"level": round(by["2022-10-01"], 4), "from": "2022-10-01", "to": "2022-10-01", "n": 1}},
        "high": {"date": hi[0], "value": round(hi[1], 2)},
        "released": released,
        "sources": [{"name": "Federal Reserve, Financial Accounts of the United States (Z.1)", "url": Z1_PAGE},
                    {"name": "Bureau of Economic Analysis, national income and product accounts", "url": BEA_PAGE}],
    }


# ═══ the whole file ══════════════════════════════════════════════════════════════════════════════════
SECTIONS = {"seven": build_seven, "financing": build_financing, "revenue": build_revenue, "predictions": build_predictions,
            "stock_value": build_stock_value}


OPTIONAL = {"stock_value"}      # a section the file can be published without: nothing else on the tab reads it


def build() -> dict:
    """The object to write to OUT. A failed section is carried from the published file and named in
    meta.warnings; with nothing to carry, the failure is raised."""
    prev = {}
    p = REPO / OUT
    if p.exists():
        try:
            prev = json.loads(p.read_text())
        except ValueError:
            prev = {}
    warnings, carried, out = [], [], {}
    for name, fn in SECTIONS.items():
        try:
            out[name] = fn(warnings)
        except Exception as e:                              # noqa: BLE001
            if name not in prev:
                if name in OPTIONAL:                        # the page leaves that one chart out; the rest stands
                    warnings.append(f"{name}: not built ({type(e).__name__}: {e}) and there is no earlier copy to show")
                    continue
                raise
            out[name] = prev[name]
            carried.append(name)
            warnings.append(f"{name}: not rebuilt ({type(e).__name__}: {e}); the last published figures are shown")
    out["meta"] = {"built": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                   "carried": carried, "warnings": warnings}
    return out


def main() -> int:
    obj = build()
    for c in obj["seven"].get("checks", []):
        print("check", c)
    t = obj["seven"]["totals"]
    print(f"seven {obj['seven']['as_of']}: index {obj['seven']['index']['data'][-1]} share {t['share']}% extra gain ${t['extra_gain']:,.0f}bn")
    for k, b in obj["seven"].get("bases", {}).items():
        print(f"base {k} ({b['from']} to {b['to']}, {b['days']} days): {b['totals']}")
        print("   ", [(c["ticker"], c["mv_base"], c["mv"]) for c in b["companies"]])
    f = obj["financing"]
    print(f"financing {f['as_of']}: {f['flows']['data'][-1]} totals {f['totals']}")
    print(f"revenue: {[(c['name'], c['latest']['value'], c['latest']['date']) for c in obj['revenue']['companies']]} total {obj['revenue']['total']['value']}")
    print(f"predictions: {[(p['question'], p['prob']) for p in obj['predictions']['picks']]}")
    sv = obj.get("stock_value")
    if sv:
        print(f"stock value: {sv['data'][0]} … {sv['data'][-1]} bases {sv['bases']} high {sv['high']} released {sv['released']}")
    for w in obj["meta"]["warnings"]:
        print("WARNING", w)
    if "--check" not in sys.argv:
        path = REPO / OUT
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")
        print("wrote", path, f"{path.stat().st_size / 1024:.0f} KB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
