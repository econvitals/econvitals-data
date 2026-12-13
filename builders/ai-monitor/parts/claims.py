#!/usr/bin/env python3
"""claims.py — California unemployment claims by exposure to AI (lab/ai-monitor/claims.json), for the
Jobs tab's “Other” sub-tab (Jason, 2026-12-13: on Other, because Unemployment is the household survey's).

Source: the California Policy Lab's California AI-Unemployment Tracker (Hyman, von Wachter and others,
2026), which publishes monthly counts of initial unemployment-insurance claims in California since
January 2017, by how exposed the claimant's last occupation is to AI (bottom quarter, middle half, top
quarter), under two measures of exposure, and by education, industry and region. One workbook,
public, released about the middle of each month for the month before:
    https://capolicylab.org/data/cait-monthly-claims.xlsx   (redirects to that month's file)
The tracker's authors agreed to its use here, with credit (Ben Hyman to Jason, 2026-12-13). The
workbook names no license; the tracker page says the data “are available for public use”.

What this part computes, for each measure of exposure (the file's `Eloundou` = “could AI do the
tasks”, and `Anthropic` = observed use of Claude):
  * four charts, each in claims-per-month terms:
      all      every claim, by exposure group (top quarter, middle half, bottom quarter)
      college  claimants with a bachelor's degree or more (Bachelors + Masters or PhD), by group
      bay      the top quarter: the Bay Area (Bay-Peninsula, East Bay and North Bay regions) against
               the rest of California (the state total minus the Bay Area, so no suppressed cell is lost)
      tech     the top quarter: Information plus Professional Services against every other industry
               (the state total minus the two); claims with no industry recorded are shared out in proportion
  * each series seasonally adjusted by the simplest transparent method — each calendar month's average
    ratio to its year's average over 2017–2019 (2018–2019 for the college series, see COLLEGE_YEARS), the three full years before the pandemic — then a
    three-month moving average (the tracker's own headline is a seasonally adjusted three-month average);
  * the months of the pandemic surge, March 2020 through January 2022, left blank, as the tracker does;
  * each series as an index, = 100 at the page's benchmark: December 2019 (`base` '2019', the default)
    or November 2022 ('2022'). Both are in the file; the page picks with ctx.state.base and draws no switch.

House pattern (builders/README.md): standard library only (the .xlsx is read with zipfile and
ElementTree); a failed fetch carries the last published file forward and says so in meta.warnings;
with nothing to carry, the run fails. Data more than 100 days old (the tracker has stopped) is named
in meta.warnings too.

    python builders/ai-monitor/parts/claims.py          # rebuild lab/ai-monitor/claims.json in place
    python builders/ai-monitor/parts/claims.py --file x.xlsx   # from a workbook on disk
"""
import datetime
import io
import json
import re
import sys
import urllib.request
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

OUT = "lab/ai-monitor/claims.json"
ROOT = Path(__file__).resolve().parents[3]
URL = "https://capolicylab.org/data/cait-monthly-claims.xlsx"
PAGE = "https://capolicylab.org/california-ai-unemployment-tracker/"
SOURCE = "California Policy Lab, California AI-Unemployment Tracker, from California EDD claims records."
CITATION = ("Hyman, B., von Wachter, T., Herrera, D., Moghadam, R., Morris, J., Motghare, S., Segal, K. (2026). "
            "Tracking AI-Related Job Loss Using Unemployment Insurance Claims Data in California. "
            "California Policy Lab, University of California.")
REPORT = ("https://capolicylab.org/wp-content/uploads/2026/06/"
          "Tracking-AI-Related-Job-Loss-Using-Unemployment-Insurance-Claims-Data-in-California.pdf")
PART_WARN = "The California claims"

MEASURES = [  # (id on the page, the workbook's name, the words on the page)
    ("eloundou", "Eloundou", "Potential"),
    ("anthropic", "Anthropic", "Observed"),
]
MEASURE_SHORT = {
    "eloundou": "Exposure: potential (Eloundou and others, 2024).",
    "anthropic": "Exposure: observed use of Claude (Anthropic Economic Index, 2025).",
}
MEASURE_NOTE = {
    "eloundou": "Exposure measured by whether a language model could cut the time an occupation’s tasks take by at least half (Eloundou and others, 2024).",
    "anthropic": "Exposure measured by how much of an occupation’s work people actually do with Claude (the Anthropic Economic Index, 2025).",
}
GROUPS = [("top", "Top 25%"), ("mid", "25th–75th percentile"), ("bottom", "Bottom 25%")]
COLLEGE = ("Bachelors", "Masters or PhD")
BAY = ("Bay-Peninsula Region", "East Bay Region", "North Bay Region")
TECH = ("Information", "Professional Services")
GAP = ("2020-03", "2022-01")          # the pandemic surge, blank as in the tracker
SEASON_YEARS = (2017, 2018, 2019)
COLLEGE_YEARS = (2018, 2019)      # education is missing for 38% of claims in January 2017, falling to 3% by January 2018:
                                  # the college series starts in 2018 and takes its seasonal factors from 2018–2019 only
BASE_MONTH = {"2019": "2019-12", "2022": "2022-11"}
HOLE = "Left out: the pandemic surge in claims"   # the hover text on the blank months (assets/charts.js reads it)
NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
      "p": "http://schemas.openxmlformats.org/package/2006/relationships"}
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December"]


# ---- reading the workbook (standard library) -------------------------------------------------------
def _fetch():
    req = urllib.request.Request(URL, headers={"User-Agent": "econvitals-data builder"})
    with urllib.request.urlopen(req, timeout=90) as r:
        return r.read()


def read_xlsx(data: bytes) -> dict:
    """{sheet name: [[cell values], ...]} — strings, floats, or None."""
    z = zipfile.ZipFile(io.BytesIO(data))
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", NS):
            shared.append("".join(t.text or "" for t in si.iter(f"{{{NS['m']}}}t")))
    rels = {r.get("Id"): r.get("Target") for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels")).findall("p:Relationship", NS)}
    out = {}
    for sh in ET.fromstring(z.read("xl/workbook.xml")).find("m:sheets", NS):
        target = rels[sh.get(f"{{{NS['r']}}}id")].lstrip("/")
        path = target if target.startswith("xl/") else "xl/" + target
        rows = []
        for row in ET.fromstring(z.read(path)).iter(f"{{{NS['m']}}}row"):
            vals = {}
            for c in row.findall("m:c", NS):
                col = re.match(r"[A-Z]+", c.get("r")).group(0)
                idx = 0
                for ch in col:
                    idx = idx * 26 + ord(ch) - 64
                t, v = c.get("t"), c.find("m:v", NS)
                if t == "s" and v is not None:
                    val = shared[int(v.text)]
                elif t == "inlineStr":
                    val = "".join(x.text or "" for x in c.iter(f"{{{NS['m']}}}t"))
                elif v is not None and v.text not in (None, ""):
                    try:
                        val = float(v.text)
                    except ValueError:
                        val = v.text
                else:
                    val = None
                vals[idx - 1] = val
            if vals:
                rows.append([vals.get(i) for i in range(max(vals) + 1)])
        out[sh.get("name")] = rows
    return out


def table(book, name):
    """The sheet as a list of dicts keyed by its header row."""
    if name not in book:
        raise RuntimeError(f"the workbook has no sheet {name!r} (sheets: {', '.join(book)})")
    rows = book[name]
    head = [str(h).strip() if h is not None else "" for h in rows[0]]
    return [dict(zip(head, r + [None] * (len(head) - len(r)))) for r in rows[1:] if any(x is not None for x in r)]


def ym(v) -> str:
    """The workbook's month (an Excel serial date, or a date string) as 'YYYY-MM'."""
    if isinstance(v, float):
        return (datetime.date(1899, 12, 30) + datetime.timedelta(days=int(v))).strftime("%Y-%m")
    s = str(v)
    if re.match(r"\d{4}-\d{2}", s):
        return s[:7]
    raise RuntimeError(f"unreadable month {v!r}")


# ---- the arithmetic ------------------------------------------------------------------------------
def months_between(a, b):
    y, m = int(a[:4]), int(a[5:7])
    out = []
    while f"{y:04d}-{m:02d}" <= b:
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def adjust(raw: dict, months: list, years=SEASON_YEARS) -> dict:
    """Seasonally adjusted three-month average of a {month: claims} series (None where it cannot be made)."""
    fac = []
    for mo in range(1, 13):
        rs = []
        for y in years:
            yr = [raw.get(f"{y}-{k:02d}") for k in range(1, 13)]
            if any(v is None for v in yr):
                raise RuntimeError(f"a series is missing months of {y}, needed for the seasonal factors")
            rs.append(yr[mo - 1] / (sum(yr) / 12))
        fac.append(sum(rs) / len(rs))
    norm = sum(fac) / 12
    fac = [f / norm for f in fac]
    sa = {}
    for k in months:
        v = raw.get(k)
        sa[k] = None if v is None or GAP[0] <= k <= GAP[1] or k < f"{years[0]}-01" else v / fac[int(k[5:7]) - 1]
    out = {}
    for i, k in enumerate(months):
        w = [sa[months[j]] for j in range(i - 2, i + 1)] if i >= 2 else [None]
        out[k] = None if any(x is None for x in w) else sum(w) / 3
    return out


def summed(rows, key, keep, measure, grp, months):
    """{month: claims} summed over the rows whose `key` is in `keep`; None if any piece is suppressed."""
    acc = {k: 0.0 for k in months}
    seen = {k: 0 for k in months}
    for r in rows:
        if r["measure"] != measure or r["q_grp"] != grp or r[key] not in keep:
            continue
        k = ym(r["month"])
        if k not in acc:
            continue
        if r["claims"] is None:
            acc[k] = None
        elif acc[k] is not None:
            acc[k] += float(r["claims"])
        seen[k] += 1
    return {k: (acc[k] if seen[k] == len(keep) else None) for k in months}


def label(k):
    return f"{MONTHS[int(k[5:7]) - 1]} {k[:4]}"


def chart(slug, title, units_lvl, cols, months, base, note, start="2017-01-01"):
    """A chart in the site's chart-file shape, as an index = 100 at the base month. `cols` is
    [(col, label, {month: sa level}, color)]."""
    bm = BASE_MONTH[base]
    rows, latest = [], {}
    series = []
    for col, lab, lvl, color in cols:
        if lvl.get(bm) in (None, 0):
            raise RuntimeError(f"{slug}: no level at the base month {bm}")
        series.append({"col": col, "label": lab, "style": "solid", "color": color})
    for k in months:
        row = {"date": k + "-01"}
        for col, _, lvl, _ in cols:
            v = lvl.get(k)
            row[col] = None if v is None else round(100 * v / lvl[bm], 1)
        if all(row[c[0]] is None for c in cols) and "2020-03" <= k <= "2022-12":
            row["_hole"] = HOLE            # keeps the row, so the line breaks across the pandemic instead of joining
        rows.append(row)
    for col, _, lvl, _ in cols:
        last = next((r for r in reversed(rows) if r[col] is not None), None)
        if last:
            latest[col] = {"date": last["date"], "value": last[col], "level": round(lvl[last["date"][:7]])}
    return {
        "slug": slug, "title": title, "type": "line", "freq": "monthly", "start_date": start,
        "units": f"Index, {label(bm)} = 100; seasonally adjusted, three-month average",
        "units_level": units_lvl,
        "source": SOURCE, "sourceUrl": PAGE, "note": note,
        "series": series, "refs": [{"y": 100, "style": "dotted"}], "date_col": "date", "columns": [c[0] for c in cols],
        "data": rows, "latest": latest,
    }


def build_from(book) -> dict:
    readme = book.get("README") or []
    title = next((str(r[0]) for r in readme if r and r[0] and "Data through" in str(r[0])), "")
    pulled = next((str(r[1]).strip() for r in readme if r and r[0] and "Date of data pull" in str(r[0]) and len(r) > 1), "")
    tot = table(book, "monthly_claims")
    edu = table(book, "monthly_claims_education")
    reg = table(book, "monthly_claims_region")
    ind = table(book, "monthly_claims_industry")
    last = max(ym(r["month"]) for r in tot)
    months = months_between("2017-01", last)
    gap_words = f"{label(GAP[0])} through {label(GAP[1])}"
    common = (f"Seasonally adjusted here (each month’s average ratio to its year over 2017–2019), as three-month averages; "
              f"the pandemic surge, {gap_words}, is left out, as in the tracker. Recent months are preliminary.")
    out = {"meta": {
        "built": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "as_of": last, "as_of_label": label(last), "workbook_title": title, "pulled": pulled,
        "source": SOURCE, "source_url": PAGE, "data_url": URL, "citation": CITATION, "report_url": REPORT,
        "measures": [{"id": i, "label": l, "note": MEASURE_NOTE[i]} for i, _, l in MEASURES],
        "groups": {"bay": list(BAY), "tech": list(TECH), "college": list(COLLEGE)},
        "gap": list(GAP), "warnings": [],
    }, "charts": {}}
    for mid, mname, _ in MEASURES:
        lv = {}
        for g, gname in GROUPS:
            lv[("all", g)] = adjust(summed(tot, "q_grp", (gname,), mname, gname, months), months)
            lv[("college", g)] = adjust(summed(edu, "edu", COLLEGE, mname, gname, months), months, COLLEGE_YEARS)
        top_tot = summed(tot, "q_grp", ("Top 25%",), mname, "Top 25%", months)
        bay = summed(reg, "region", BAY, mname, "Top 25%", months)
        tech = summed(ind, "industry", TECH, mname, "Top 25%", months)
        rest_bay = {k: (None if top_tot[k] is None or bay[k] is None else top_tot[k] - bay[k]) for k in months}
        # The industry is unknown for 10-14% of claims in 2017-2019, almost none in 2021-2025 and ~8% in March-July
        # 2026: the unknown claims are spread over industries in proportion to the known ones, so a change in how
        # many are unknown does not move the series.
        miss = {k: 0.0 for k in months}
        for r in ind:
            if r["measure"] == mname and r["q_grp"] == "Top 25%" and r["industry"] == "Missing" and r["claims"] is not None:
                if ym(r["month"]) in miss:
                    miss[ym(r["month"])] = float(r["claims"])
        tech = {k: (None if tech[k] is None or top_tot[k] is None or top_tot[k] - miss[k] <= 0
                    else tech[k] * top_tot[k] / (top_tot[k] - miss[k])) for k in months}
        rest_tech = {k: (None if top_tot[k] is None or tech[k] is None else top_tot[k] - tech[k]) for k in months}
        lv["bay"], lv["restbay"] = adjust(bay, months), adjust(rest_bay, months)
        lv["tech"], lv["resttech"] = adjust(tech, months), adjust(rest_tech, months)
        three = lambda pre: [("top", "Most exposed quarter", lv[(pre, "top")], "red"),
                             ("mid", "Middle half", lv[(pre, "mid")], "gray"),
                             ("bottom", "Least exposed quarter", lv[(pre, "bottom")], "blue")]
        out["charts"][mid] = {}
        for base in BASE_MONTH:
            out["charts"][mid][base] = {
                "all": chart(f"ai-monitor-ca-claims-{mid}", "California Unemployment Claims by Exposure to AI",
                             "Claims a month", three("all"), months, base, f"{common} {MEASURE_SHORT[mid]}"),
                "college": chart(f"ai-monitor-ca-claims-college-{mid}", "Claims by College Graduates, by Exposure to AI",
                                 "Claims a month", three("college"), months, base,
                                 f"Claimants with a bachelor’s degree or more. Starts in 2018: education was not recorded for many claims in 2017. {common.replace('2017–2019', '2018–2019')} {MEASURE_SHORT[mid]}", "2018-01-01"),
                "bay": chart(f"ai-monitor-ca-claims-bay-{mid}", "Most Exposed Quarter: Bay Area and the Rest of California",
                             "Claims a month",
                             [("bay", "Bay Area", lv["bay"], "red"), ("rest", "Rest of California", lv["restbay"], "blue")],
                             months, base,
                             f"The Bay Area is the tracker’s Bay-Peninsula, East Bay and North Bay regions, by county of residence. {common} {MEASURE_SHORT[mid]}"),
                "tech": chart(f"ai-monitor-ca-claims-tech-{mid}", "Most Exposed Quarter: Information and Professional Services",
                              "Claims a month",
                              [("tech", "Information and professional services", lv["tech"], "red"),
                               ("rest", "All other industries", lv["resttech"], "blue")],
                              months, base,
                              f"By the industry of the claimant’s last employer; claims whose industry is not recorded (up to 14% in some years) are shared out in proportion to those whose industry is. {common} {MEASURE_SHORT[mid]}"),
            }
    return out


def build(today=None, data: bytes = None):
    path = ROOT / OUT
    old = json.loads(path.read_text()) if path.exists() else None
    try:
        doc = build_from(read_xlsx(data if data is not None else _fetch()))
    except Exception as e:                       # carry the last good file forward, and say so
        if not old:
            raise
        doc = old
        doc["meta"]["warnings"] = [w for w in doc["meta"].get("warnings", []) if not w.startswith(PART_WARN)]
        doc["meta"]["warnings"].append(f"{PART_WARN} could not be read; the figures shown are the last ones fetched (through {doc['meta']['as_of_label']}). [{type(e).__name__}]")
        return doc
    today = today or datetime.date.today()
    y, m = (int(x) for x in doc["meta"]["as_of"].split("-"))
    if (today - datetime.date(y, m, 1)).days > 100:
        doc["meta"]["warnings"].append(f"{PART_WARN} have not been updated since {doc['meta']['as_of_label']}.")
    return doc


if __name__ == "__main__":
    data = Path(sys.argv[sys.argv.index("--file") + 1]).read_bytes() if "--file" in sys.argv else None
    out = build(data=data)
    (ROOT / OUT).write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n")
    a = out["charts"]["eloundou"]["2019"]["all"]["latest"]
    print(f"wrote {OUT}: through {out['meta']['as_of_label']}; most exposed quarter (could-do measure) "
          f"{a['top']['value']} (Dec 2019 = 100), {a['top']['level']:,} claims a month; warnings: {out['meta']['warnings'] or 'none'}")
