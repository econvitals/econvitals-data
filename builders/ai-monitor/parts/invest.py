#!/usr/bin/env python3
"""parts/invest.py — technology investment as a share of GDP, for the AI Monitor's "Investment and trade" tab.

Nearly everything on that tab is an existing chart file (econvitals-data/data/<slug>.json, kept
current by the chartbook's own jobs) and needs no builder. This part adds what no chart file
carries: current-dollar business investment in technology next to GDP, from the Bureau of Economic
Analysis's own quarterly flat file (the same file parts/booms.py reads):

    https://apps.bea.gov/national/Release/TXT/NipaDataQ.txt     (millions of dollars, annual rates)

    A191RC     Gross domestic product
    A679RC     Private fixed investment in information processing equipment and software
    Y034RC     Information processing equipment
    B935RC     Computers and peripheral equipment
    B985RC     Software
    LA001282   Data centers (structures; published separately from the first quarter of 2020)

What it writes (lab/ai-monitor/invest.json), each chart in the shape of the site's chart files:

  charts.tech_share   Investment in information processing equipment and software as a percent of
                      GDP, quarterly from 1980, with `peak` (the highest quarter before 2010: the
                      top of the 1990s technology boom) and `latest`.
  charts.tech_parts   The same investment by kind, percent of GDP, quarterly from 2019: computers
                      and peripheral equipment, other information processing equipment (Y034RC less
                      B935RC: communication, medical and other equipment), software, and
                      data-center structures (empty before 2020, when BEA has no separate line).
  gdp                 GDP in billions of dollars at an annual rate, quarterly from 2014: what the
                      page divides Census construction spending by for its percent-of-GDP tile.
  latest              The latest quarter's levels (billions) and shares, for the tiles.

No key. Nothing here reads FRED, and nothing is estimated: every number is a published level or the
ratio of two of them. (Until 2026-12-10 this part built two electricity series, from BLS and the
Energy Information Administration; Jason took electricity off the page that day and they went with
it. The old part is in git history.)

If BEA's file cannot be read, or comes back ending earlier than what is published, the file already
published is carried forward whole and the reason goes into meta.warnings; with nothing published
in this shape to carry forward, build() raises.

    python builders/ai-monitor/parts/invest.py                 # build and write lab/ai-monitor/invest.json
    python builders/ai-monitor/parts/invest.py --check         # build, print a summary, write nothing
    python builders/ai-monitor/parts/invest.py --cache DIR     # reuse the download in DIR (development)
"""
from __future__ import annotations

import datetime as dt
import json
import sys
import time
import urllib.request
from pathlib import Path

OUT = "lab/ai-monitor/invest.json"

REPO = Path(__file__).resolve().parents[3]
UA = "Econvitals (econvitals.org) feedback@econvitals.org"
BEA_Q = "https://apps.bea.gov/national/Release/TXT/NipaDataQ.txt"
BEA_PAGE = "https://www.bea.gov/itable/national-gdp-and-personal-income"
CACHE: Path | None = None            # set by --cache; None = always download

GDP, TECH, EQUIP, COMPUTERS, SOFTWARE, DC = "A191RC", "A679RC", "Y034RC", "B935RC", "B985RC", "LA001282"
SHARE_FIRST = "1980Q1"               # the long view: the personal-computer era on, both booms in sight
PARTS_FIRST = "2019Q1"
GDP_FIRST = "2014Q1"
SOURCE = "Bureau of Economic Analysis; Econvitals calculations."


def _get(url: str, name: str, tries: int = 4) -> bytes:
    if CACHE and (CACHE / name).exists():
        return (CACHE / name).read_bytes()
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=240) as r:
                b = r.read()
            if CACHE:
                CACHE.mkdir(parents=True, exist_ok=True)
                (CACHE / name).write_bytes(b)
            return b
        except Exception as e:  # noqa: BLE001 — retried, then raised
            last = e
            time.sleep(3 * (i + 1))
    raise RuntimeError(f"{url}: {last}")


def _qi(q: str) -> int:
    return int(q[:4]) * 4 + int(q[5]) - 1


def _date(q: str) -> str:
    """'2026Q3' → '2026-07-01' (the quarter's first month, as the site's quarterly chart files date it)."""
    return f"{q[:4]}-{(int(q[5]) - 1) * 3 + 1:02d}-01"


def load_bea() -> dict[str, dict[str, float]]:
    want = {GDP, TECH, EQUIP, COMPUTERS, SOFTWARE, DC}
    out: dict[str, dict[str, float]] = {c: {} for c in want}
    txt = _get(BEA_Q, "NipaDataQ.txt").decode("utf-8-sig")
    for line in txt.splitlines():
        code, _, rest = line.partition(",")
        if code in want:
            per, _, val = rest.partition(",")
            out[code][per] = float(val.strip().strip('"').replace(",", ""))
    for c in want:
        if len(out[c]) < 20:
            raise RuntimeError(f"BEA flat file: series {c} missing or short ({len(out[c])} quarters)")
    last = max(out[GDP])
    for c in want:
        if max(out[c]) != last:
            raise RuntimeError(f"BEA flat file: series {c} ends in {max(out[c])}, GDP in {last}")
    # no quarter may be missing between a series's first and last
    for c in want:
        qs = sorted(out[c], key=_qi)
        if _qi(qs[-1]) - _qi(qs[0]) + 1 != len(qs):
            raise RuntimeError(f"BEA flat file: series {c} has a missing quarter")
    # the two pieces must add to the total BEA prints (to rounding in millions)
    for q in (last, "2000Q4", "2019Q4"):
        if abs(out[EQUIP][q] + out[SOFTWARE][q] - out[TECH][q]) > 2:
            raise RuntimeError(f"BEA flat file: equipment plus software does not equal the total in {q}")
    return out


def fetch() -> dict:
    B = load_bea()
    g = B[GDP]
    last = max(g, key=_qi)
    pct = lambda code, q: round(B[code][q] / g[q] * 100, 3)          # noqa: E731
    quarters = lambda first: [q for q in sorted(g, key=_qi) if _qi(q) >= _qi(first)]  # noqa: E731

    share = [{"date": _date(q), "tech": pct(TECH, q)} for q in quarters(SHARE_FIRST)]
    early = [r for r in share if r["date"] < "2010-01-01"]
    peak = max(early, key=lambda r: r["tech"])

    parts = []
    for q in quarters(PARTS_FIRST):
        parts.append({
            "date": _date(q),
            "computers": pct(COMPUTERS, q),
            "other_equipment": round((B[EQUIP][q] - B[COMPUTERS][q]) / g[q] * 100, 3),
            "software": pct(SOFTWARE, q),
            "data_centers": pct(DC, q) if q in B[DC] else None,
        })

    bn = lambda code, q: round(B[code][q] / 1000, 1)                 # noqa: E731
    return {
        "charts": {
            "tech_share": {
                "slug": "ai-monitor-tech-investment-share-gdp",
                "title": "Investment in Information Processing Equipment and Software",
                "type": "line", "freq": "quarterly", "units": "Percent of GDP",
                "source": SOURCE, "source_url": BEA_PAGE,
                "series": [{"col": "tech", "label": "Information processing equipment and software"}],
                "columns": ["tech"], "date_col": "date", "data": share,
                "peak": {"date": peak["date"], "value": peak["tech"]},
                "latest": {"date": share[-1]["date"], "value": share[-1]["tech"]},
                "through": share[-1]["date"],
            },
            "tech_parts": {
                "slug": "ai-monitor-tech-investment-by-kind",
                "title": "Investment in Computers, Software and Data-Center Structures",
                "type": "line", "freq": "quarterly", "units": "Percent of GDP",
                "source": SOURCE, "source_url": BEA_PAGE,
                "series": [
                    {"col": "software", "label": "Software"},
                    {"col": "computers", "label": "Computers and peripheral equipment"},
                    {"col": "other_equipment", "label": "Other information processing equipment"},
                    {"col": "data_centers", "label": "Data-center structures"},
                ],
                "columns": ["software", "computers", "other_equipment", "data_centers"],
                "date_col": "date", "data": parts,
                "data_centers_first": _date(min(B[DC], key=_qi)),
                "through": parts[-1]["date"],
            },
        },
        "gdp": {"units": "Billions of dollars, annual rate", "source": "Bureau of Economic Analysis.",
                "source_url": BEA_PAGE,
                "data": [{"date": _date(q), "value": bn(GDP, q)} for q in quarters(GDP_FIRST)]},
        "latest": {"date": _date(last), "quarter": last, "gdp_bn": bn(GDP, last),
                   "tech_bn": bn(TECH, last), "tech_pct": pct(TECH, last),
                   "computers_bn": bn(COMPUTERS, last), "software_bn": bn(SOFTWARE, last),
                   "data_centers_bn": bn(DC, last), "data_centers_pct": pct(DC, last)},
    }


def build() -> dict:
    prev = None
    f = REPO / OUT
    if f.exists():
        try:
            prev = json.loads(f.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 — an unreadable old file is the same as none
            prev = None
    # only a file in THIS shape can stand in (the file published before 2026-12-10 held electricity)
    if prev and not (isinstance(prev.get("charts"), dict) and "tech_share" in prev["charts"] and prev.get("latest")):
        prev = None
    warnings: list[str] = []
    try:
        got = fetch()
        if prev and got["latest"]["date"] < prev["latest"]["date"]:
            raise RuntimeError("the fetch ends earlier than the data already published")
    except Exception as e:  # noqa: BLE001 — carried forward and reported, or raised
        if not prev:
            raise RuntimeError(f"BEA: {e} — and nothing published to carry forward") from e
        got = {k: prev[k] for k in ("charts", "gdp", "latest")}
        warnings.append(f"BEA’s quarterly file could not be read ({' '.join(str(e).split())[:200]}); "
                        f"showing the last published figures, through {prev['latest']['quarter']}.")
    return {
        "meta": {
            "built": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "warnings": warnings,
            "sources": [{"name": "Bureau of Economic Analysis, National Income and Product Accounts",
                         "url": BEA_PAGE, "file": BEA_Q}],
        },
        **got,
    }


def _same_but_built(a: dict, b: dict) -> bool:
    strip = lambda o: {k: v for k, v in o.items() if k != "meta"}     # noqa: E731
    return strip(a) == strip(b) and a.get("meta", {}).get("warnings") == b.get("meta", {}).get("warnings")


if __name__ == "__main__":
    if "--cache" in sys.argv:
        CACHE = Path(sys.argv[sys.argv.index("--cache") + 1])
    obj = build()
    L, S = obj["latest"], obj["charts"]["tech_share"]
    print(f"through {L['quarter']}: technology investment ${L['tech_bn']:,.1f}B = {L['tech_pct']}% of GDP; "
          f"data-center structures ${L['data_centers_bn']:,.1f}B = {L['data_centers_pct']}%")
    print(f"tech_share: {len(S['data'])} quarters from {S['data'][0]['date']}; earlier peak {S['peak']}")
    print(f"tech_parts: {len(obj['charts']['tech_parts']['data'])} quarters; latest {obj['charts']['tech_parts']['data'][-1]}")
    for w in obj["meta"]["warnings"]:
        print("WARNING", w)
    if "--check" in sys.argv:
        sys.exit(0)
    out = REPO / OUT
    if out.exists():
        try:
            if _same_but_built(json.loads(out.read_text(encoding="utf-8")), obj):
                print("nothing new; file left as it was")
                sys.exit(0)
        except ValueError:
            pass
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n", encoding="utf-8")
    print("wrote", out)
