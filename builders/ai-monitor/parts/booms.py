#!/usr/bin/env python3
"""booms.py — the AI Monitor's “this boom against earlier ones” section (Overview tab).

Lines each boom up by QUARTERS SINCE IT BEGAN and packs, for every measure, one chart-file-shaped
object whose x column is `q` (0 = the episode's starting quarter) and whose other columns are the
episodes. Everything is fetched from its publisher; nothing reads FRED and nothing calls
api.bls.gov.

    Measure                         Publisher's file
    invest, hardware, imports       BEA NIPA flat file      https://apps.bea.gov/national/Release/TXT/NipaDataQ.txt
    stocks                          Robert Shiller          https://shillerdata.com/  (ie_data.xls; needs `xlrd`)
    jobs, jobs91                    BLS payroll survey      https://download.bls.gov/pub/time.series/ce/ce.data.01a.CurrentSeasAE
    productivity                    BLS productivity        https://download.bls.gov/pub/time.series/pr/pr.data.1.AllData

Episodes (start, end) follow Jason Furman's Occasional Post “What Pushes Back If AI Busts”
(2026-11-30; replication: econvitals/replication posts/2026-11-30-what-pushes-back) where it defines
them: technology 1991Q4–2000Q4, housing 2000Q4–2005Q4, and the same industry lists for jobs. The AI
boom starts in 2022Q4 (ChatGPT, November 30, 2022); the post measures AI investment from 2023Q4.

Only COMPLETE quarters are used (a quarter of monthly data needs all three months), so every
measure of an episode stops at the same kind of point.

The contract (site repo, lab/ai-monitor/docs/CONTRACT.md §2): OUT and build().  A source that
fails is carried forward from the last published file and named in meta.warnings; with no earlier
file to carry from, build() raises.

    python builders/ai-monitor/parts/booms.py                 # writes <repo>/lab/ai-monitor/booms.json
    python builders/ai-monitor/parts/booms.py --site ../site  # and the same file into the site folder
    python builders/ai-monitor/parts/booms.py --cache DIR     # reuse downloads in DIR (development)
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

OUT = "lab/ai-monitor/booms.json"
ROOT = Path(__file__).resolve().parents[3]
UA = "Econvitals (econvitals.org) feedback@econvitals.org"
CACHE: Path | None = None            # set by --cache; None = always download

BEA_Q = "https://apps.bea.gov/national/Release/TXT/NipaDataQ.txt"
BLS_CE = "https://download.bls.gov/pub/time.series/ce/ce.data.01a.CurrentSeasAE"
BLS_PR = "https://download.bls.gov/pub/time.series/pr/pr.data.1.AllData"
SHILLER_HOME = "https://shillerdata.com/"

PRE, POST = 4, 12                    # quarters shown before the start and after the end

# ── episodes ───────────────────────────────────────────────────────────────────────────────────
EPISODES = [
    {"id": "ai", "label": "AI boom", "start": "2022Q4", "end": None, "color": "blue", "default": True,
     "start_text": "fourth quarter of 2022",
     "why": "OpenAI released ChatGPT on November 30, 2022. Jason Furman’s Occasional Posts measure the "
            "rise in AI investment from the fourth quarter of 2023, when it began to climb; starting a "
            "year earlier keeps the run-up in stock prices in view."},
    {"id": "tech91", "label": "1990s technology boom", "start": "1991Q4", "end": "2000Q4", "color": "orange",
     "default": True, "start_text": "fourth quarter of 1991",
     "why": "The span used for the telecom and computer boom in Jason Furman’s Occasional Post “What "
            "Pushes Back If AI Busts”: from the fourth quarter of 1991, the first year of the expansion "
            "that followed the 1990–91 recession, to the fourth quarter of 2000."},
    {"id": "tech95", "label": "Dot-com boom, from Netscape", "start": "1995Q3", "end": "2000Q4", "color": "gold",
     "default": False, "start_text": "third quarter of 1995",
     "why": "The same boom dated from Netscape’s initial public offering on August 9, 1995, a common "
            "marker for the start of the internet stock boom. It ends in the same quarter, the fourth "
            "of 2000."},
    {"id": "housing", "label": "2000s housing boom", "start": "2000Q4", "end": "2005Q4", "color": "green",
     "default": True, "start_text": "fourth quarter of 2000",
     "why": "The span used for the housing boom in “What Pushes Back If AI Busts”: the fourth quarter of "
            "2000 to the fourth quarter of 2005, around when residential investment reached its high as a "
            "share of GDP."},
    {"id": "shale", "label": "2010–14 shale boom", "start": "2009Q4", "end": "2014Q4", "color": "gray",
     "default": False, "start_text": "fourth quarter of 2009",
     "why": "The quarter before 2010, the first full year of the shale drilling boom, to the fourth "
            "quarter of 2014, when the fall in oil prices ended it."},
]
EP = {e["id"]: e for e in EPISODES}

# BEA codes (current dollars; the flat file is in millions at annual rates)
GDP = "A191RC"
INVEST = {  # the boom's own assets
    "ai": ["A679RC", "LA001282"], "tech91": ["A679RC", "LA001282"], "tech95": ["A679RC", "LA001282"],
    "housing": ["A011RC"], "shale": ["E318RC"],
}
HARDWARE = ["B935RC", "C275RC", "C314RC", "LA001282"]   # computers, communication equipment, communication structures, data centers
IMPORTS = ["B852RC"]                                    # imports of computers, peripherals and parts
ZERO_BEFORE = {"LA001282": "2020Q1"}                    # data centers: not published separately before 2020

# BLS payroll series (seasonally adjusted, thousands); the lists of “What Pushes Back If AI Busts”
PAYROLLS = "CES0000000001"
TECHJ = ["CES5051700001", "CES3133400001", "CES6054150001", "CES5051800001", "CES5051900001"]
JOBS = {
    "ai": TECHJ + ["CES2023620001", "CES2023800201", "CES2023700001", "CES3133500001"],
    "tech91": TECHJ + ["CES2023700001"], "tech95": TECHJ + ["CES2023700001"],
    "housing": ["CES2023610001", "CES2023800101"],
    "shale": ["CES1021100001", "CES1021300001"],
}
# The AI boom's own list is wider than the 1990s boom's (it adds nonresidential building, nonresidential
# specialty trades and electrical equipment), so the two are not the same thing side by side. JOBS_SAME
# puts the AI boom and both datings of the 1990s boom on ONE list, the 1990s boom's.
JOBS_SAME = {e: JOBS["tech91"] for e in ("ai", "tech91", "tech95")}
PROD = "PRS85006093"                                    # nonfarm business labor productivity, index


# ── small helpers ──────────────────────────────────────────────────────────────────────────────
def qi(q: str) -> int:
    return int(q[:4]) * 4 + int(q[5]) - 1


def qs(i: int) -> str:
    return f"{i // 4}Q{i % 4 + 1}"


def get(url: str, name: str, ua: str = UA, tries: int = 4) -> bytes:
    if CACHE and (CACHE / name).exists():
        return (CACHE / name).read_bytes()
    err = None
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": ua})
            with urllib.request.urlopen(req, timeout=240) as r:
                b = r.read()
            if CACHE:
                CACHE.mkdir(parents=True, exist_ok=True)
                (CACHE / name).write_bytes(b)
            return b
        except Exception as e:            # noqa: BLE001 — retried, then raised
            err = e
            time.sleep(3 * (k + 1))
    raise RuntimeError(f"{url}: {err}")


def monthly_to_quarterly(m: dict[str, float]) -> dict[str, float]:
    """{'2026-09': v} → {'2026Q3': mean}; only quarters with all three months."""
    acc: dict[str, list[float]] = {}
    for ym, v in m.items():
        y, mo = int(ym[:4]), int(ym[5:7])
        acc.setdefault(f"{y}Q{(mo - 1) // 3 + 1}", []).append(v)
    return {q: sum(v) / 3 for q, v in acc.items() if len(v) == 3}


# ── sources ────────────────────────────────────────────────────────────────────────────────────
def load_bea() -> dict[str, dict[str, float]]:
    want = {GDP, *HARDWARE, *IMPORTS, *(c for v in INVEST.values() for c in v)}
    out: dict[str, dict[str, float]] = {c: {} for c in want}
    txt = get(BEA_Q, "NipaDataQ.txt").decode("utf-8-sig")
    for line in txt.splitlines():
        code, _, rest = line.partition(",")
        if code in want:
            per, _, val = rest.partition(",")
            out[code][per] = float(val.strip().strip('"').replace(",", ""))
    for c in want:
        if len(out[c]) < 20:
            raise RuntimeError(f"BEA flat file: series {c} missing or short ({len(out[c])} quarters)")
    return out


def bea_share(B: dict, codes: list[str]) -> dict[str, float]:
    """Sum of the codes as a percent of GDP, for every quarter where each code is published
    (a code in ZERO_BEFORE counts as zero before its first quarter)."""
    out = {}
    for q, g in B[GDP].items():
        tot = 0.0
        for c in codes:
            v = B[c].get(q)
            if v is None:
                if c in ZERO_BEFORE and q < ZERO_BEFORE[c]:
                    v = 0.0
                else:
                    tot = None
                    break
            tot += v
        if tot is not None:
            out[q] = 100 * tot / g
    return out


def load_ce() -> dict[str, dict[str, float]]:
    want = {PAYROLLS, *(s for v in JOBS.values() for s in v)}
    m: dict[str, dict[str, float]] = {s: {} for s in want}
    for line in get(BLS_CE, "ce.data.01a.CurrentSeasAE").decode("utf-8", "replace").splitlines():
        p = line.split("\t")
        sid = p[0].strip()
        if sid in want and len(p) >= 4 and p[2].strip().startswith("M") and p[2].strip() != "M13":
            m[sid][f"{p[1].strip()}-{p[2].strip()[1:]}"] = float(p[3])
    for s in want:
        if len(m[s]) < 200:
            raise RuntimeError(f"BLS payroll file: series {s} missing or short ({len(m[s])} months)")
    return {s: monthly_to_quarterly(v) for s, v in m.items()}


def jobs_share(C: dict, ids: list[str]) -> dict[str, float]:
    out = {}
    for q, tot in C[PAYROLLS].items():
        if all(q in C[i] for i in ids):
            out[q] = 100 * sum(C[i][q] for i in ids) / tot
    return out


def load_prod() -> dict[str, float]:
    out = {}
    for line in get(BLS_PR, "pr.data.1.AllData").decode("utf-8", "replace").splitlines():
        p = line.split("\t")
        if p[0].strip() == PROD and len(p) >= 4 and p[2].strip() in ("Q01", "Q02", "Q03", "Q04"):
            out[f"{p[1].strip()}Q{p[2].strip()[2]}"] = float(p[3])
    if len(out) < 200:
        raise RuntimeError(f"BLS productivity file: {PROD} missing or short ({len(out)} quarters)")
    return out


def load_shiller() -> tuple[dict[str, float], str]:
    """Real S&P Composite price (price ÷ CPI, both columns of Shiller's file), quarterly average of
    the monthly figures. The file's address changes with every upload, so it is read off the home page."""
    import xlrd  # noqa: PLC0415 — the one non-standard dependency, only for this source
    if CACHE and (CACHE / "ie_data.xls").exists():
        raw, url = (CACHE / "ie_data.xls").read_bytes(), SHILLER_HOME
    else:
        page = get(SHILLER_HOME, "shiller.html", ua="Mozilla/5.0").decode("utf-8", "replace")
        m = re.search(r'(?:https?:)?//[^"\'\s<>()]+/ie_data\.xls[^"\'\s<>()]*', page)
        if not m:
            raise RuntimeError("shillerdata.com: no ie_data.xls link on the home page")
        url = m.group(0)
        url = "https:" + url if url.startswith("//") else url
        raw = get(url, "ie_data.xls", ua="Mozilla/5.0")
    ws = xlrd.open_workbook(file_contents=raw).sheet_by_name("Data")
    head = next((r for r in range(ws.nrows) if str(ws.cell_value(r, 0)).strip() == "Date"), None)
    if head is None:
        raise RuntimeError("Shiller ie_data.xls: no header row starting 'Date'")
    names = [str(v).strip() for v in ws.row_values(head)]
    cp, cc = names.index("P"), names.index("CPI")
    real: dict[str, float] = {}
    for r in range(head + 1, ws.nrows):
        d, p, c = ws.cell_value(r, 0), ws.cell_value(r, cp), ws.cell_value(r, cc)
        if not isinstance(d, float) or not isinstance(p, float) or not isinstance(c, float):
            continue
        y = int(d)
        mo = int(round((d - y) * 100))
        real[f"{y}-{mo:02d}"] = p / c
    if len(real) < 1500:
        raise RuntimeError(f"Shiller ie_data.xls: only {len(real)} monthly rows parsed")
    # The file's newest month is a single day's close with an estimated CPI, so a quarter counts
    # only once the calendar quarter is over.
    today = dt.date.today()
    this_q = f"{today.year}Q{(today.month - 1) // 3 + 1}"
    return {q: v for q, v in monthly_to_quarterly(real).items() if q < this_q}, url


# ── packing ────────────────────────────────────────────────────────────────────────────────────
def window(ep: dict, last_q: str) -> tuple[int, int]:
    s = qi(ep["start"])
    e = min(qi(ep["end"]) + POST if ep["end"] else qi(last_q), qi(last_q))
    return s, e


def pack(mid: str, level: dict[str, dict[str, float]], kind: str, decimals: int, peak: str,
         title: str, units: dict, source: str, source_url: str, note: str, label: str) -> dict:
    """level[ep_id] = {quarter: value}.  kind 'share' keeps levels (percent); kind 'index' rebases each
    episode to 100 at its base quarter.  Rows are keyed by q = quarters since the episode's start."""
    eps, rows, latest, base = [], {}, {}, {}
    for e in EPISODES:
        ser = level.get(e["id"])
        if not ser:
            continue
        last_q = max(ser)
        s, end = window(e, last_q)
        # base quarter: the start, or the first quarter after it where the series exists
        bq = next((i for i in range(s, end + 1) if qs(i) in ser), None)
        if bq is None:
            continue
        b = ser[qs(bq)]
        eps.append(e["id"])
        base[e["id"]] = {"q": bq - s, "quarter": qs(bq), "value": round(b, 4)}
        for i in range(s - PRE, end + 1):
            v = ser.get(qs(i))
            if v is None:
                continue
            if kind == "index":
                v = 100 * v / b
            rows.setdefault(i - s, {"q": i - s})[e["id"]] = round(v, 4)
            latest[e["id"]] = {"date": qs(i), "q": i - s, "value": round(v, 4)}
    if "ai" not in eps:
        raise RuntimeError(f"{mid}: no data for the AI boom")
    return {
        "id": mid, "label": label, "kind": kind, "decimals": decimals, "peak": peak, "episodes": eps,
        "base": base, "units": units, "sourceUrl": source_url,
        "chart": {
            "slug": f"ai-monitor-booms-{mid}", "title": title, "type": "line", "freq": "quarterly",
            "units": units["level"], "source": source, "sourceUrl": source_url, "note": note,
            "xlabel": "Quarters since the boom began", "date_col": "q",
            "series": [{"col": i, "label": EP[i]["label"], "color": EP[i]["color"], "style": "solid"} for i in eps],
            "columns": eps, "data": [rows[k] for k in sorted(rows)], "latest": latest,
        },
    }


def build_measures() -> tuple[list[dict], list[str], list[dict]]:
    """Returns (measures, failed measure ids → handled by build(), sources)."""
    measures, failed, sources = [], [], []

    def attempt(ids: list[str], fn):
        try:
            measures.extend(fn())
        except Exception as e:            # noqa: BLE001 — recorded; build() carries forward or raises
            failed.extend((i, f"{type(e).__name__}: {e}") for i in ids)

    def from_bea():
        B = load_bea()
        last = max(B[GDP])
        sources.append({"name": "Bureau of Economic Analysis, National Income and Product Accounts",
                        "url": "https://www.bea.gov/data/gdp/gross-domestic-product", "file": BEA_Q, "through": last})
        inv = {e: bea_share(B, c) for e, c in INVEST.items()}
        hw = bea_share(B, HARDWARE)
        im = bea_share(B, IMPORTS)
        bea_src = "Bureau of Economic Analysis; Econvitals calculations."
        bea_url = "https://www.bea.gov/data/gdp/gross-domestic-product"
        return [
            pack("invest", inv, "share", 2, "max", "Investment in Each Boom’s Own Assets",
                 {"level": "Percent of GDP", "change": "Percentage points of GDP, change since the boom began"},
                 bea_src, bea_url,
                 "Nominal investment as a share of nominal GDP. AI and technology booms: private investment in "
                 "information processing equipment and software, plus data centers (published separately only "
                 "since 2020). Housing boom: residential investment. Shale boom: mining exploration, shafts and wells.",
                 "Investment in the boom’s own assets"),
            pack("hardware", {e: hw for e in ("ai", "tech91", "tech95")}, "share", 2, "max",
                 "Technology Hardware and Structures Investment",
                 {"level": "Percent of GDP", "change": "Percentage points of GDP, change since the boom began"},
                 bea_src, bea_url,
                 "Nominal private investment in computers and peripheral equipment, communication equipment, "
                 "communication structures and data centers (published separately only since 2020) as a share of "
                 "nominal GDP: the narrower definition, without software, used in Jason Furman’s Occasional Posts.",
                 "Technology hardware and structures"),
            pack("imports", {e: im for e in ("ai", "tech91", "tech95")}, "share", 2, "max",
                 "Imports of Computers, Peripherals and Parts",
                 {"level": "Percent of GDP", "change": "Percentage points of GDP, change since the boom began"},
                 bea_src, bea_url,
                 "Nominal imports of computers, peripherals and parts as a share of nominal GDP. Semiconductors and "
                 "telecommunications equipment are left out because BEA publishes them separately only from 1999.",
                 "Imports of computers"),
        ]

    def from_shiller():
        S, url = load_shiller()
        sources.append({"name": "Robert Shiller, U.S. stock market data", "url": SHILLER_HOME, "file": url, "through": max(S)})
        return [pack("stocks", {e["id"]: S for e in EPISODES}, "index", 0, "max", "Real Stock Prices",
                     {"level": "Index, quarter the boom began = 100", "change": "Percent change since the boom began"},
                     "Robert Shiller; Econvitals calculations.", SHILLER_HOME,
                     "The S&P Composite price index divided by the consumer price index, both from Robert Shiller’s "
                     "monthly file, averaged over each quarter. Prices only, without dividends. The whole market in "
                     "every episode, not the boom’s own companies.",
                     "Real stock prices")]

    def from_ce():
        C = load_ce()
        sources.append({"name": "Bureau of Labor Statistics, Current Employment Statistics",
                        "url": "https://www.bls.gov/ces/", "file": BLS_CE, "through": max(C[PAYROLLS])})
        same = pack("jobs91", {e: jobs_share(C, ids) for e, ids in JOBS_SAME.items()}, "share", 2, "max",
                    "Jobs in the 1990s Boom’s Industries",
                    {"level": "Percent of all payroll jobs", "change": "Percentage points of payroll jobs, change since the boom began"},
                    "Bureau of Labor Statistics; Econvitals calculations.", "https://www.bls.gov/ces/",
                    "Seasonally adjusted payroll jobs, quarterly averages, as a share of all nonfarm payroll jobs. One list "
                    "of industries for every boom shown, the 1990s technology boom’s: telecommunications; computer and "
                    "electronic product manufacturing; computer systems design; data processing and hosting; web search "
                    "and other information services; and heavy and civil engineering construction. The measure before "
                    "this one gives the AI boom its own, wider list.",
                    "Jobs in the 1990s boom’s industries")
        return [same,
                pack("jobs", {e: jobs_share(C, ids) for e, ids in JOBS.items()}, "share", 2, "max",
                     "Jobs in Each Boom’s Own Industries",
                     {"level": "Percent of all payroll jobs", "change": "Percentage points of payroll jobs, change since the boom began"},
                     "Bureau of Labor Statistics; Econvitals calculations.", "https://www.bls.gov/ces/",
                     "Seasonally adjusted payroll jobs, quarterly averages, as a share of all nonfarm payroll jobs. "
                     "Each boom has its own list of industries, and the lists differ. Technology and AI booms: telecommunications; computer and electronic product manufacturing; "
                     "computer systems design; data processing and hosting; web search and other information services; "
                     "and heavy and civil engineering construction. The AI boom adds nonresidential building and "
                     "specialty trade contractors and electrical equipment manufacturing, an upper bound because those "
                     "also build factories and other buildings, so the AI boom’s line is not on the same list as the "
                     "1990s boom’s; the next measure puts both on the 1990s list. Housing boom: residential building and residential "
                     "specialty trade contractors, measured from the first quarter of 2001, when the contractor series "
                     "begins. Shale boom: oil and gas extraction and support activities for mining. "
                     "Jason Furman’s Occasional Post “What Pushes Back If AI Busts” reports the change in the same "
                     "jobs as a percent of payrolls at each boom’s start; this chart shows their share of payrolls "
                     "quarter by quarter.",
                     "Jobs in the boom’s own industries")]

    def from_pr():
        P = load_prod()
        sources.append({"name": "Bureau of Labor Statistics, Productivity", "url": "https://www.bls.gov/productivity/",
                        "file": BLS_PR, "through": max(P)})
        return [pack("prod", {e["id"]: P for e in EPISODES}, "index", 1, "end", "Labor Productivity",
                     {"level": "Index, quarter the boom began = 100", "change": "Percent change since the boom began"},
                     "Bureau of Labor Statistics; Econvitals calculations.", "https://www.bls.gov/productivity/",
                     "Output per hour in the nonfarm business sector, the whole economy’s business sector in every "
                     "episode, not the boom’s own industries.",
                     "Productivity")]

    attempt(["invest", "hardware", "imports"], from_bea)
    attempt(["stocks"], from_shiller)
    attempt(["jobs", "jobs91"], from_ce)
    attempt(["prod"], from_pr)
    return measures, failed, sources


ORDER = ["invest", "hardware", "stocks", "jobs", "jobs91", "prod", "imports"]


def build() -> dict:
    measures, failed, sources = build_measures()
    warnings = []
    if failed:
        prev_path = ROOT / OUT
        prev = json.loads(prev_path.read_text()) if prev_path.exists() else None
        old = {m["id"]: m for m in (prev or {}).get("measures", [])}
        old_src = {s["name"]: s for s in (prev or {}).get("meta", {}).get("sources", [])}
        for mid, why in failed:
            if mid not in old:
                raise RuntimeError(f"booms: {mid} failed ({why}) and there is no earlier file to carry it from")
            measures.append(old[mid])
            warnings.append(f"{mid}: carried forward from the file built {prev['meta'].get('built')} — {why}")
        have = {s["name"] for s in sources}
        sources.extend(s for n, s in old_src.items() if n not in have)
    measures.sort(key=lambda m: ORDER.index(m["id"]))
    ai_age = min(m["chart"]["latest"]["ai"]["q"] for m in measures)
    return {
        "meta": {
            "built": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "as_of": max(m["chart"]["latest"]["ai"]["date"] for m in measures),
            "ai_age_quarters": ai_age,
            "pre_quarters": PRE, "post_quarters": POST,
            "warnings": warnings, "sources": sources,
        },
        "episodes": EPISODES,
        "measures": measures,
    }


def main(argv: list[str]) -> int:
    global CACHE
    site = None
    if "--cache" in argv:
        CACHE = Path(argv[argv.index("--cache") + 1])
    if "--site" in argv:
        site = Path(argv[argv.index("--site") + 1])
    obj = build()
    text = json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"
    targets = [ROOT / OUT] + ([site / OUT] if site else [])
    for t in targets:
        t.parent.mkdir(parents=True, exist_ok=True)
        t.write_text(text, encoding="utf-8")
        print(f"wrote {t} ({len(text):,} bytes)")
    for w in obj["meta"]["warnings"]:
        print("WARNING:", w, file=sys.stderr)
    return 1 if obj["meta"]["warnings"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
