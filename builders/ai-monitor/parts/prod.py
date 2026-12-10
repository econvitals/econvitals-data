#!/usr/bin/env python3
"""parts/prod.py — the data behind the AI Monitor's Productivity tab that is not already a chart file.

Writes `lab/ai-monitor/prod.json`. The tab's standing charts (the level against the Congressional
Budget Office's January 2020 projection, growth, unit labor costs, the labor share) are the site's
own chart files and need nothing from here. This part adds four blocks, each from its publisher.
EVERYTHING IS MEASURED FROM THE END OF 2019 (Jason, 2026-12-10: no other base on this tab): 2019 Q4
for quarterly data, calendar 2019 for annual data.

  productivity   Bureau of Labor Statistics flat file (download.bls.gov/pub/time.series/pr, never the
             API), nonfarm business output per hour (PRS85006093): the index in 2019 Q4 and in the
             latest quarter, growth between them at an annual rate, and the 2007 Q4 – 2019 Q4 pace,
             all unrounded. The page computes its headline from the site's chart of the same index
             and uses these as the pace to set it against and as a check.
  tfp.fernald    Federal Reserve Bank of San Francisco, “Total Factor Productivity”, the quarterly
             series produced by John Fernald (frbsf.org/wp-content/uploads/quarterly_tfp.xlsx): for
             the business sector, total factor productivity (`dtfp`) and utilization-adjusted total
             factor productivity (`dtfp_util` = dtfp − dutil). The workbook gives growth at an annual
             rate as 400 × the change in the natural log; this part cumulates it to an index with
             2019 Q4 = 100. The vintage is the “Produced on …” line of the workbook's readme sheet.
  tfp.bls        Bureau of Labor Statistics, Total Factor Productivity, annual
             (download.bls.gov/pub/time.series/mp): the private nonfarm business sector's total
             factor productivity (MPU4910012) and output per hour (MPU4910062), as indexes with
             2019 = 100.
  industry       Growth in output per hour since 2019 against AI exposure, by industry. The
             productivity side is the same BLS file (mp): labor productivity for the 61 industries of
             its industry accounts, which together cover the private business sector. The exposure
             side is the site's Industries data (tools/trend-gaps/industries.json in this
             repository: 542 payroll industries, each with the GPT exposure score of Eloundou and
             coauthors and the Felten score). Each payroll industry is assigned by its NAICS code to
             the BLS industry that contains it, and an industry's exposure is the average of its
             payroll industries' scores weighted by their 2019 jobs. See `build_industry` for the
             three places where the two files use different editions of NAICS. The block reports how
             many payroll industries were assigned, the share of jobs they hold, and the correlation
             with and without the industries that hold the Industries data's “computer and software”
             group — the page prints all three.

             WHY NOT BLS's detailed industry productivity (pub/time.series/ip, about 450
             industries)? Tried on 2026-12-10: matched to the 542 by exact NAICS code it reaches 88
             of them, 21 percent of jobs, and 3 of the 55 most exposed (none of the nine computer and
             software industries): that program covers mining, utilities, manufacturing, trade and
             a selection of services, and is still on the 2017 NAICS. A scatter from it would say
             nothing about the industries the question is about.

“Who is using AI” (Census, Ramp, Anthropic, OpenAI, Google, the dated survey figures) was built here
until 2026-12-10; it is parts/use.py → use.json now.

A FAILED SOURCE IS CARRIED FORWARD AND SAID SO: each block is fetched on its own; when one fails its
last published block is kept and the failure is written to `meta.warnings`. With nothing to carry
forward the block is left out (the page draws without it) and the warning says so.

    python builders/ai-monitor/parts/prod.py                 # write lab/ai-monitor/prod.json here
    python builders/ai-monitor/parts/prod.py --site DIR      # also write DIR/lab/ai-monitor/prod.json

Standard library plus `requests` only.
"""
from __future__ import annotations

import datetime as dt
import io
import json
import math
import re
import sys
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

import requests

OUT = "lab/ai-monitor/prod.json"
REPO = Path(__file__).resolve().parents[3]
UA = {"User-Agent": "Econvitals (econvitals.org) feedback@econvitals.org"}
BLS_PAGE = "https://www.bls.gov/productivity/"


def _get(url, headers=UA, timeout=180):
    r = requests.get(url, headers=headers, timeout=timeout)
    r.raise_for_status()
    return r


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


def _rate(a, b, years):
    """Growth from a to b over `years`, percent a year, compounded."""
    return 100 * ((b / a) ** (1 / years) - 1)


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



# ── productivity: output per hour, nonfarm business, from the BLS flat file ─────────────────────
BLS_PR = "https://download.bls.gov/pub/time.series/pr/pr.data.1.AllData"
BLS_PR_SERIES = "PRS85006093"                        # nonfarm business, output per hour, index


def build_productivity() -> dict:
    idx = {}
    for line in _get(BLS_PR).text.splitlines()[1:]:
        p = line.split("\t")
        if len(p) >= 4 and p[0].strip() == BLS_PR_SERIES and re.fullmatch(r"Q0[1-4]", p[2].strip()):
            try:
                idx[(int(p[1]), int(p[2].strip()[2]))] = float(p[3])
            except ValueError:
                pass
    a, b = idx.get((2007, 4)), idx.get((2019, 4))
    if not a or not b:
        raise RuntimeError(f"BLS {BLS_PR_SERIES}: no index for 2007 Q4 or 2019 Q4")
    last = max(idx)
    years = (last[0] - 2019) + (last[1] - 4) / 4
    if years <= 0:
        raise RuntimeError(f"BLS {BLS_PR_SERIES}: nothing after 2019 Q4")
    return {"pace_2007q4_2019q4": round(_rate(a, b, 12), 4),
            "rate_since_2019q4": round(_rate(b, idx[last], years), 4),
            "index_2019q4": b, "index_latest": idx[last],
            "series": BLS_PR_SERIES, "source": "Bureau of Labor Statistics, Productivity and Costs",
            "page": BLS_PAGE, "through": f"{last[0]}-{3 * last[1] - 2:02d}-01"}


# ── total factor productivity, quarterly: the San Francisco Fed's series by John Fernald ────────
FERNALD_XLSX = "https://www.frbsf.org/wp-content/uploads/quarterly_tfp.xlsx"
FERNALD_PAGE = "https://www.frbsf.org/research-and-insights/data-and-indicators/total-factor-productivity-tfp/"
_MON = {m: i + 1 for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July",
                                         "August", "September", "October", "November", "December"])}


def build_fernald() -> dict:
    wb = read_xlsx(_get(FERNALD_XLSX).content, {"readme", "quarterly"})
    produced = None
    for row in wb["readme"]:
        m = re.search(r"Produced on (\w+) (\d{1,2}), (\d{4})", " ".join(str(x) for x in row if x))
        if m and m.group(1) in _MON:
            produced = f"{m.group(3)}-{_MON[m.group(1)]:02d}-{int(m.group(2)):02d}"
            break
    q = wb["quarterly"]
    head = next(r for r in q if r and r[0] == "date")
    need = ["dtfp", "dutil", "dtfp_util", "dLP", "dY_inc"]
    if not all(c in head for c in need):
        raise RuntimeError(f"quarterly_tfp.xlsx: the columns changed ({head})")
    col = {c: head.index(c) for c in need}
    rows = []
    for r in q:
        m = re.fullmatch(r"(\d{4}):Q([1-4])", str(r[0] or ""))
        if not m:
            continue                                  # the note, the header and the summary rows at the foot

        def val(c):
            v = r[col[c]] if col[c] < len(r) else None
            return float(v) if v not in (None, "") else None
        rows.append({"y": int(m.group(1)), "q": int(m.group(2)), **{c: val(c) for c in need}})
    rows = [r for r in rows if r["dtfp"] is not None and r["dtfp_util"] is not None]
    keys = [(r["y"], r["q"]) for r in rows]
    if (2007, 4) not in keys or (2019, 4) not in keys or keys[-1] <= (2019, 4):
        raise RuntimeError("quarterly_tfp.xlsx: the quarters needed are not there")
    i07, i19 = keys.index((2007, 4)), keys.index((2019, 4))
    if keys[i19 + 1:] != [(2020 + k // 4, k % 4 + 1) for k in range(len(keys) - i19 - 1)]:
        raise RuntimeError("quarterly_tfp.xlsx: a quarter is missing after 2019 Q4")

    def index(c):                                     # 2019 Q4 = 100; growth is 400 × the change in the log
        lev, out = 0.0, {}
        for i in range(i19 + 1, len(rows)):
            lev += rows[i][c] / 400
            out[i] = 100 * math.exp(lev)
        lev = 0.0
        out[i19] = 100.0
        for i in range(i19, i07, -1):
            lev -= rows[i][c] / 400
            out[i - 1] = 100 * math.exp(lev)
        return out

    def pace(c, i0, i1):                              # percent a year, compounded, from quarter i0 to quarter i1
        return round(100 * (math.exp(sum(rows[i][c] for i in range(i0 + 1, i1 + 1)) / 100 / (i1 - i0)) - 1), 4)

    t, u = index("dtfp"), index("dtfp_util")
    data = [{"date": f"{rows[i]['y']}-{3 * rows[i]['q'] - 2:02d}-01", "tfp": round(t[i], 3), "tfp_util": round(u[i], 3)}
            for i in range(i07, len(rows))]
    last = rows[-1]
    n = len(rows) - 1
    ch = _chart(
        "aim-tfp-quarterly", "Total Factor Productivity", "Index, 2019 Q4 = 100",
        "Federal Reserve Bank of San Francisco, series produced by John Fernald; Econvitals calculations.", FERNALD_PAGE,
        "Business sector, quarterly. Total factor productivity is growth in output less the contributions of "
        "capital and of hours worked adjusted for the skills of the workforce. The second line also takes "
        "out changes in how intensively workers and equipment are used, which rise and fall with the "
        "business cycle. The published quarterly growth rates are cumulated to an index.",
        [{"col": "tfp", "label": "Total factor productivity"},
         {"col": "tfp_util", "label": "Adjusted for utilization"}], data, "quarterly")
    return {"page": FERNALD_PAGE, "file": FERNALD_XLSX, "produced": produced,
            "citation": "John G. Fernald, “A Quarterly, Utilization-Adjusted Series on Total Factor Productivity,” "
                        "Federal Reserve Bank of San Francisco Working Paper 2012-19",
            "paper": "https://www.frbsf.org/wp-content/uploads/wp12-19bk.pdf",
            "through": f"{last['y']}-{3 * last['q'] - 2:02d}-01",
            "income_side_missing_latest": last["dY_inc"] is None,
            "since_2019q4": {"tfp": pace("dtfp", i19, n), "tfp_util": pace("dtfp_util", i19, n), "output_per_hour": pace("dLP", i19, n)},
            "pace_2007q4_2019q4": {"tfp": pace("dtfp", i07, i19), "tfp_util": pace("dtfp_util", i07, i19), "output_per_hour": pace("dLP", i07, i19)},
            "chart": ch}


# ── BLS total factor productivity (annual): the major-sector series and the industry accounts ───
BLS_MP = "https://download.bls.gov/pub/time.series/mp/"
MP_TFP, MP_LP = "MPU4910012", "MPU4910062"            # private nonfarm business: TFP; output per hour (indexes)
_mp = {}


def _mp_files() -> dict:
    """The three BLS files, read once per run: {'data': {series: {year: value}}, 'series': [...], 'sector': {...}, 'stamp': …}."""
    if _mp:
        return _mp

    def table(name):
        lines = _get(BLS_MP + name).text.splitlines()
        head = [h.strip() for h in lines[0].split("\t")]
        return [dict(zip(head, [x.strip() for x in ln.split("\t")])) for ln in lines[1:] if ln.strip()]

    data = {}
    for r in table("mp.data.1.AllData"):
        try:
            data.setdefault(r["series_id"], {})[int(r["year"])] = float(r["value"])
        except (KeyError, ValueError):
            pass
    stamp = None
    try:                                              # the folder listing gives the day the data file was posted
        m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})[^<]*<A HREF=\"[^\"]*mp\.data\.1\.AllData\"", _get(BLS_MP).text)
        if m:
            stamp = f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
    except Exception:
        stamp = None
    _mp.update({"data": data, "series": table("mp.series"), "sector": {r["sector_code"]: r for r in table("mp.sector")}, "stamp": stamp})
    return _mp


def build_tfp_bls() -> dict:
    mp = _mp_files()
    t, l = mp["data"].get(MP_TFP, {}), mp["data"].get(MP_LP, {})
    if 2007 not in t or 2019 not in t or max(t) <= 2019 or 2019 not in l:
        raise RuntimeError("BLS total factor productivity: the years needed are not there")
    last = max(t)
    data = [{"date": f"{y}-01-01", "tfp": round(100 * t[y] / t[2019], 3), "lp": round(100 * l[y] / l[2019], 3) if y in l else None}
            for y in sorted(t) if y >= 2007]
    ch = _chart(
        "aim-tfp-annual", "Total Factor Productivity, Official Annual Measure", "Index, 2019 = 100",
        "Bureau of Labor Statistics, Total Factor Productivity; Econvitals calculations.", BLS_PAGE,
        "Private nonfarm business sector, annual averages. Total factor productivity is output per unit of "
        "capital and labor combined, with labor adjusted for the skills of the workforce. Output per hour "
        "grows faster because it also rises when each worker has more capital to work with.",
        [{"col": "tfp", "label": "Total factor productivity"}, {"col": "lp", "label": "Output per hour"}], data, "annual")
    return {"page": BLS_PAGE, "series": {"tfp": MP_TFP, "output_per_hour": MP_LP}, "through": last, "file_date": mp["stamp"],
            "since_2019": {"tfp": round(_rate(t[2019], t[last], last - 2019), 4), "output_per_hour": round(_rate(l[2019], l[last], last - 2019), 4)},
            "pace_2007_2019": {"tfp": round(_rate(t[2007], t[2019], 12), 4), "output_per_hour": round(_rate(l[2007], l[2019], 12), 4)},
            "chart": ch}


# ── output per hour by industry against AI exposure ─────────────────────────────────────────────
INDUSTRIES = "tools/trend-gaps/industries.json"      # the site's Industries data, in this repository
# BLS's industry accounts are on the 2017 NAICS; the payroll industries are on the 2022 edition. At the level
# of these 61 industries the two differ in three places, handled here and said in the chart's note:
#   2022 code 513 (publishing, with software) is 2017's 511;
#   2022 code 516 (broadcasting and content providers) is placed with 2017's 515 (broadcasting), though part of
#       it (streaming services and social networks, 2022's 5162) sat with data processing and internet
#       publishing (518, 519) under the 2017 edition;
#   retail trade was renumbered throughout, but BLS's accounts carry retail as one industry (44, 45).
NAICS_2022_TO_2017 = {"513": "511", "516": "515"}
# shorter names for the chart's labels and table (BLS's own name is kept beside it in the file)
SHORT = {"5415": "Computer systems design", "0518": "Data processing and information services",
         "0511": "Publishing, including software", "5250": "Computer and electronic products"}
# and shorter still, for the labels on a phone
SHORTER = {"5415": "Computer systems design", "0518": "Data processing", "0511": "Publishing and software",
           "5250": "Computers and electronics"}


def _naics_list(name):
    """'Other transportation equipment (NAICS 3364-3369)' → ['3364', …, '3369']; None for a sector with no NAICS codes."""
    m = re.search(r"\(NAICS ([^)]*)\)", name)
    if not m or re.search(r"[A-Za-z]", m.group(1)):
        return None
    out = []
    for part in m.group(1).split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-")
            if len(b) < len(a):
                b = a[:len(a) - len(b)] + b
            out += [str(v) for v in range(int(a), int(b) + 1)]
        elif part:
            out.append(part)
    return out


def _corr(xs, ys, ws=None):
    """(correlation, slope of y on x), weighted when ws is given."""
    ws = ws or [1.0] * len(xs)
    W = sum(ws)
    mx, my = sum(w * x for w, x in zip(ws, xs)) / W, sum(w * y for w, y in zip(ws, ys)) / W
    sxy = sum(w * (x - mx) * (y - my) for w, x, y in zip(ws, xs, ys))
    sxx, syy = sum(w * (x - mx) ** 2 for w, x in zip(ws, xs)), sum(w * (y - my) ** 2 for w, y in zip(ws, ys))
    return round(sxy / math.sqrt(sxx * syy), 4), round(sxy / sxx, 4)


def build_industry() -> dict:
    mp = _mp_files()
    J = json.loads((REPO / INDUSTRIES).read_text(encoding="utf-8"))
    first = int(J["first"][:4]) * 12 + int(J["first"][5:7]) - 1
    i19 = 2019 * 12 - first                            # January 2019 in each industry's monthly series
    if i19 < 0 or J["months"] < i19 + 12:
        raise RuntimeError("the Industries data does not cover 2019")
    # the BLS industries that contain no other BLS industry: its most detailed, non-overlapping set
    codes = {c: _naics_list(s["sector_name"]) for c, s in mp["sector"].items()}
    codes = {c: v for c, v in codes.items() if v}
    inside = lambda a, b: a != b and all(any(y.startswith(x) for x in codes[a]) for y in codes[b])   # b lies within a
    leaves = [c for c in codes if not any(inside(c, o) for o in codes)]
    if not 55 <= len(leaves) <= 70:
        raise RuntimeError(f"BLS industry accounts: {len(leaves)} most-detailed industries (61 expected)")
    lp = {r["sector_code"]: r["series_id"] for r in mp["series"] if r["measure_code"] == "06" and r["duration_code"] == "2"}
    tf = {r["sector_code"]: r["series_id"] for r in mp["series"] if r["measure_code"] == "01" and r["duration_code"] == "2"}

    def home(k):
        """The BLS industry containing a payroll industry's NAICS code (its first code, where it lists several)."""
        k = k.split(",")[0]
        k = NAICS_2022_TO_2017.get(k[:3], k[:3]) + k[3:]
        if k[:2] in ("44", "45"):
            k = "44"
        best = None
        for c in leaves:
            for p in codes[c]:
                if k.startswith(p) and (best is None or len(p) > best[1]):
                    best = (c, len(p))
        return best[0] if best else None

    tech = set(next((g["members"] for g in J["groups"] if g["id"] == "tech"), []))
    agg, unassigned, total = {}, [], 0.0
    for x in J["ind"]:
        jobs = sum(x["v"][i19:i19 + 12]) / 12 / 10    # thousands (the file holds hundreds)
        total += jobs
        c = home(x["k"])
        if not c or c not in lp:
            unassigned.append({"naics": x["k"], "name": x["n"], "jobs_2019": round(jobs, 1)})
            continue
        a = agg.setdefault(c, {"jobs": 0.0, "g": 0.0, "f": 0.0, "n": 0, "tech": 0})
        a["jobs"] += jobs
        a["g"] += x["g"] * jobs
        a["f"] += x["f"] * jobs
        a["n"] += 1
        a["tech"] += x["c"] in tech
    rows = []
    for c, a in agg.items():
        d, t = mp["data"][lp[c]], mp["data"].get(tf.get(c), {})
        last = max(d)
        if 2019 not in d or 2007 not in d or last <= 2019:
            raise RuntimeError(f"BLS industry accounts: {c} lacks 2007, 2019 or a later year")
        name = mp["sector"][c]["sector_name"]
        rows.append({"code": c, "name": SHORT.get(c) or re.sub(r"\s*\(NAICS [^)]*\)", "", name), "bls_name": name, **({"short": SHORTER[c]} if c in SHORTER else {}),
                     "naics": ", ".join(codes[c]) if len(codes[c]) <= 4 else f"{codes[c][0]}–{codes[c][-1]}",
                     "payroll_industries": a["n"], "jobs_2019": round(a["jobs"], 1),
                     "exposure": round(a["g"] / a["jobs"], 4), "felten": round(a["f"] / a["jobs"], 4),
                     "growth": round(_rate(d[2019], d[last], last - 2019), 3), "through": last,
                     "pace_2007_2019": round(_rate(d[2007], d[2019], 12), 3),
                     "tfp_growth": round(_rate(t[2019], t[last], last - 2019), 3) if 2019 in t and last in t else None,
                     "computer": a["tech"] > 0})
    rows.sort(key=lambda r: -r["exposure"])
    ends = {r["through"] for r in rows}
    if len(ends) != 1:
        raise RuntimeError(f"BLS industry accounts: the industries end in different years ({sorted(ends)})")
    covered = sum(r["jobs_2019"] for r in rows)
    n_assigned = sum(r["payroll_industries"] for r in rows)
    if len(rows) < 50 or covered / total < 0.95:
        raise RuntimeError(f"industry match too thin: {len(rows)} industries, {covered / total:.0%} of jobs")

    def stats(sel):
        x, y, w = [r["exposure"] for r in sel], [r["growth"] for r in sel], [r["jobs_2019"] for r in sel]
        dy = [r["growth"] - r["pace_2007_2019"] for r in sel]
        r1, s1 = _corr(x, y)
        r2, s2 = _corr(x, y, w)
        r3, _ = _corr(x, dy)
        return {"n": len(sel), "r": r1, "slope": s1, "r_weighted": r2, "slope_weighted": s2, "r_change_in_pace": r3}

    comp = [r for r in rows if r["computer"]]
    return {"through": ends.pop(), "file_date": mp["stamp"], "page": BLS_PAGE,
            "exposure_source": "Eloundou, Manning, Mishkin and Rock (2023)", "exposure_url": "https://arxiv.org/abs/2303.10130",
            "match": {"payroll_industries": len(J["ind"]), "assigned": n_assigned, "bls_industries": len(rows),
                      "share_of_jobs": round(covered / total, 4), "unassigned": unassigned,
                      "bls_without_payroll": sorted(re.sub(r"\s*\(NAICS [^)]*\)", "", mp["sector"][c]["sector_name"]) for c in leaves if c not in agg),
                      "industries_vintage": J.get("meta", {}).get("vintage")},
            "computer": [r["name"] for r in comp], "computer_share_of_jobs": round(sum(r["jobs_2019"] for r in comp) / covered, 4),
            "stats": {"all": stats(rows), "without_computer": stats([r for r in rows if not r["computer"]])},
            "rows": rows}


def build() -> dict:
    prev = {}
    p = REPO / OUT
    if p.exists():
        try:
            prev = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            prev = {}
    warnings, out = [], {}

    def block(name, fn, old):
        try:
            return fn()
        except Exception as e:                      # carry the last published block forward, and say so
            if old is None:
                warnings.append(f"{name}: not built ({type(e).__name__}: {e}) and nothing published to carry forward")
                return None
            warnings.append(f"{name}: not refreshed ({type(e).__name__}: {e}); showing the block published earlier")
            return old

    for name, fn in (("productivity", build_productivity), ("industry", build_industry)):
        b = block(name, fn, prev.get(name))
        if b is not None:
            out[name] = b
    tfp = {}
    for name, fn in (("fernald", build_fernald), ("bls", build_tfp_bls)):
        b = block(f"tfp.{name}", fn, (prev.get("tfp") or {}).get(name))
        if b is not None:
            tfp[name] = b
    if tfp:
        out["tfp"] = tfp
    out = {k: out[k] for k in ("productivity", "tfp", "industry") if k in out}
    if not out:
        raise RuntimeError("no block could be built and nothing was published to carry forward: " + "; ".join(warnings))
    out["meta"] = {
        "built": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "warnings": warnings,
        "asof": {**({"productivity": out["productivity"]["through"]} if "productivity" in out else {}),
                 **({"tfp_quarterly": tfp["fernald"]["through"]} if "fernald" in tfp else {}),
                 **({"tfp_annual": tfp["bls"]["through"]} if "bls" in tfp else {}),
                 **({"industry": out["industry"]["through"]} if "industry" in out else {})},
    }
    return out


def main(argv):
    obj = build()
    prev_path = REPO / OUT
    text = json.dumps(obj, ensure_ascii=False, indent=1, allow_nan=False) + "\n"
    if prev_path.exists():                           # commit only on change: `built` alone is not a change
        try:
            old = json.loads(prev_path.read_text(encoding="utf-8"))
            if {k: v for k, v in old.items() if k != "meta"} == {k: v for k, v in obj.items() if k != "meta"} \
                    and old.get("meta", {}).get("warnings") == obj["meta"]["warnings"]:
                print("prod: nothing new")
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
