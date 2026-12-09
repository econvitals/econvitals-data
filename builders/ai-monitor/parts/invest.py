#!/usr/bin/env python3
"""parts/invest.py — the two electricity series of the AI Monitor's "Investment and trade" tab.

Everything else on that tab is an existing chart file (econvitals-data/data/<slug>.json, kept
current by the chartbook's own jobs) and needs no builder. This part adds the two series no chart
file carries:

  cpi_electricity   The consumer price of electricity against consumer prices overall, monthly,
                    seasonally adjusted, from January 2000. BLS flat files at download.bls.gov
                    (cu.data.12.USHousing for CUSR0000SEHF01, cu.data.1.AllItems for CUSR0000SA0);
                    never api.bls.gov.
  commercial_sales  Sales of electricity to commercial customers, 12-month totals, in the five
                    states the Energy Information Administration named on June 28, 2024 as
                    having fast growth in commercial demand from data centers and other large
                    computing facilities (Virginia, Texas, Arizona, North Dakota, Utah), and in
                    all other states. EIA API v2, electricity/retail-sales (forms EIA-861 and
                    EIA-861M), monthly from January 2001. Needs EIA_API_KEY (environment, or
                    ~/.config/macro-dashboard/.env for a local run).

Both are packed in the shape of the site's chart files, so the page's one renderer draws them.

BOTH BENCHMARKS ARE IN THE FILE (Jason, 2026-12-09: pre-COVID is the standard benchmark, November
2022 the option). Each chart carries `bases`, keyed "2019" and "2022": the level every series is
indexed to, and the change from it to the latest reading, so the page switches without a rebuild.
  cpi_electricity   "2019" = the average of the twelve monthly indexes of 2019; "2022" = November
                    2022. `since` also gives the change in electricity relative to all items.
  commercial_sales  the series is a 12-month total, so "2019" = the total for calendar 2019 (the
                    row dated December 2019, which is twelve times the 2019 monthly average) and
                    "2022" = the 12 months through November 2022.

A source that fails is carried forward from the file already published (lab/ai-monitor/invest.json
in this repo) and named in meta.warnings; if there is nothing to carry forward, build() raises.
A fetch that comes back shorter than what is published, or with a hole, counts as a failure.

    python builders/ai-monitor/parts/invest.py            # build and write lab/ai-monitor/invest.json
    python builders/ai-monitor/parts/invest.py --check    # build, print a summary, write nothing
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

OUT = "lab/ai-monitor/invest.json"

REPO = Path(__file__).resolve().parents[3]
UA = "Econvitals (econvitals.org) feedback@econvitals.org"
BLS = "https://download.bls.gov/pub/time.series/cu/"
EIA = "https://api.eia.gov/v2/electricity/retail-sales/data/"
CPI_FIRST = "2000-01"
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]

# The states EIA itself named ("Commercial electricity demand grew fastest in states with rapid
# computing facility growth", Today in Energy, June 28, 2024): Virginia and Texas added the most,
# North Dakota grew fastest, and Arizona and Utah are the western states it singles out.
EIA_NOTE_URL = "https://www.eia.gov/todayinenergy/detail.php?id=62409"
STATES = [("VA", "Virginia", "va"), ("TX", "Texas", "tx"), ("AZ", "Arizona", "az"),
          ("ND", "North Dakota", "nd"), ("UT", "Utah", "ut")]


def _get(url: str, tries: int = 3, timeout: int = 90) -> bytes:
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001 — retried, then raised
            last = e
            time.sleep(2 * (i + 1))
    raise RuntimeError(f"fetch failed: {url.split('api_key=')[0]} ({last})")


def _month_label(ym: str) -> str:
    y, m = ym.split("-")
    return f"{MONTHS[int(m) - 1]} {y}"


def _env_key(name: str) -> str | None:
    v = os.environ.get(name)
    if v:
        return v
    f = Path.home() / ".config" / "macro-dashboard" / ".env"
    if f.exists():
        for line in f.read_text().splitlines():
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return None


# ── the two benchmarks ──────────────────────────────────────────────────────────────────────────
def _pct(now: float, then: float) -> float:
    return round((now / then - 1) * 100, 2)


def _cpi_bases(data: list[dict]) -> dict:
    """The level each index is measured from under each benchmark, and the change since."""
    cols = ["electricity", "all_items"]
    y19 = [r for r in data if r["date"].startswith("2019-")]
    nov = [r for r in data if r["date"] == "2022-11-01"]
    if len(y19) != 12 or len(nov) != 1:
        raise RuntimeError("BLS consumer price files: 2019 or November 2022 is incomplete")
    last = data[-1]
    lv = {"2019": {c: round(sum(r[c] for r in y19) / 12, 4) for c in cols},
          "2022": {c: nov[0][c] for c in cols}}
    out = {}
    for b, label in (("2019", "2019 average"), ("2022", "November 2022")):
        ch = {c: _pct(last[c], lv[b][c]) for c in cols}
        ch["relative"] = _pct(last["electricity"] / lv[b]["electricity"],
                              last["all_items"] / lv[b]["all_items"])
        out[b] = {"label": label, "level": lv[b], "since": ch, "through": last["date"]}
    out["2019"]["months"] = 12
    out["2022"]["date"] = "2022-11-01"
    return out


def _sales_bases(data: list[dict], cols: list[str]) -> dict:
    by = {r["date"]: r for r in data}
    if "2019-12-01" not in by or "2022-11-01" not in by:
        raise RuntimeError("EIA retail sales: the 2019 or November 2022 total is missing")
    last = data[-1]
    out = {}
    for b, d, label in (("2019", "2019-12-01", "the year 2019"),
                        ("2022", "2022-11-01", "the 12 months through November 2022")):
        out[b] = {"label": label, "date": d, "level": {c: by[d][c] for c in cols},
                  "since": {c: _pct(last[c], by[d][c]) for c in cols}, "through": last["date"]}
    return out


# ── BLS: the consumer price of electricity and all items ─────────────────────────────────────────
def _bls_series(text: str, sid: str) -> dict[str, float]:
    out = {}
    for line in text.splitlines():
        if not line.startswith(sid):
            continue
        p = [x.strip() for x in line.split("\t")]
        if len(p) < 4 or p[0] != sid or not p[2].startswith("M") or p[2] == "M13":
            continue
        try:
            out[f"{p[1]}-{p[2][1:]}"] = float(p[3])
        except ValueError:
            continue          # a missing month (October 2025) is printed as "-"
    return out


def build_cpi() -> dict:
    elec = _bls_series(_get(BLS + "cu.data.12.USHousing").decode("latin-1"), "CUSR0000SEHF01")
    allit = _bls_series(_get(BLS + "cu.data.1.AllItems").decode("latin-1"), "CUSR0000SA0")
    months = sorted(m for m in elec if m in allit and m >= CPI_FIRST)
    if len(months) < 300:
        raise RuntimeError(f"BLS consumer price files: only {len(months)} months in common")
    data = [{"date": m + "-01", "electricity": elec[m], "all_items": allit[m]} for m in months]
    last = data[-1]
    return {
        "slug": "ai-monitor-electricity-cpi",
        "title": "The Consumer Price of Electricity and Consumer Prices Overall",
        "type": "line", "freq": "monthly", "start_date": CPI_FIRST + "-01",
        "units": "Consumer price index, 1982–84 = 100, seasonally adjusted",
        "source": "Bureau of Labor Statistics, Consumer Price Index.",
        "source_url": "https://www.bls.gov/cpi/",
        "note": "Consumer price index for all urban consumers, U.S. city average, seasonally "
                "adjusted: electricity, and all items.",
        "legend": "below",
        "series": [{"col": "electricity", "label": "Electricity"},
                   {"col": "all_items", "label": "All items"}],
        "columns": ["electricity", "all_items"],
        "date_col": "date",
        "data": data,
        "latest": {"electricity": {"date": last["date"], "value": last["electricity"]},
                   "all_items": {"date": last["date"], "value": last["all_items"]}},
        "through": _month_label(months[-1]),
        "bases": _cpi_bases(data),
    }


# ── EIA: sales of electricity to commercial customers, by state ──────────────────────────────────
def build_sales() -> dict:
    key = _env_key("EIA_API_KEY")
    if not key:
        raise RuntimeError("EIA_API_KEY is not set")
    ids = [s[0] for s in STATES] + ["US"]
    q = [("api_key", key), ("frequency", "monthly"), ("data[0]", "sales"),
         ("facets[sectorid][]", "COM"), ("sort[0][column]", "period"),
         ("sort[0][direction]", "asc"), ("length", "5000")]
    q += [("facets[stateid][]", s) for s in ids]
    raw = {s: {} for s in ids}
    offset = 0
    while True:
        j = json.loads(_get(EIA + "?" + urllib.parse.urlencode(q + [("offset", str(offset))])))
        rows = j["response"]["data"]
        for r in rows:
            if r.get("sales") is None:
                continue
            if r.get("sales-units") != "million kilowatt hours":
                raise RuntimeError(f"EIA changed its units: {r.get('sales-units')}")
            raw[r["stateid"]][r["period"]] = float(r["sales"]) / 1000.0     # billion kWh
        offset += len(rows)
        if not rows or offset >= int(j["response"]["total"]):
            break
    months = sorted(set.intersection(*[set(raw[s]) for s in ids]))
    if len(months) < 280:
        raise RuntimeError(f"EIA retail sales: only {len(months)} months for every state")
    # every month from the first to the last must be there (a hole would break a 12-month total)
    y, m = map(int, months[0].split("-"))
    want = []
    while f"{y:04d}-{m:02d}" <= months[-1]:
        want.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    if want != months:
        raise RuntimeError("EIA retail sales: a month is missing inside the series")
    data = []
    for i in range(11, len(months)):
        win = months[i - 11:i + 1]
        row = {"date": months[i] + "-01"}
        named = 0.0
        for sid, _, col in STATES:
            v = sum(raw[sid][k] for k in win)
            row[col] = round(v, 3)
            named += v
        us = sum(raw["US"][k] for k in win)
        row["us"] = round(us, 3)
        row["other"] = round(us - named, 3)
        data.append(row)
    last = data[-1]
    cols = [c for _, _, c in STATES] + ["other", "us"]
    return {
        "slug": "ai-monitor-commercial-electricity-sales",
        "title": "Electricity Sold to Commercial Customers",
        "type": "line", "freq": "monthly", "start_date": data[0]["date"],
        "units": "Billions of kilowatt-hours, 12-month total",
        "source": "U.S. Energy Information Administration, forms EIA-861 and EIA-861M.",
        "source_url": "https://www.eia.gov/electricity/data/browser/",
        "note": "Sales of electricity to commercial customers, which include data centers, "
                "summed over the 12 months ending in each month. The five states are those the "
                "Energy Information Administration named in June 2024 as having fast growth in "
                "commercial demand from data centers and other large computing facilities. "
                "Commercial sales cover every commercial customer, not data centers alone, and "
                "the latest months are preliminary.",
        "legend": "below",
        "series": [{"col": c, "label": n} for _, n, c in STATES]
                  + [{"col": "other", "label": "All other states"},
                     {"col": "us", "label": "United States"}],
        "columns": cols,
        "date_col": "date",
        "data": data,
        "latest": {c: {"date": last["date"], "value": last[c]} for c in cols},
        "through": _month_label(months[-1]),
        "bases": _sales_bases(data, cols),
        "states_named_by": {"publisher": "U.S. Energy Information Administration",
                            "title": "Commercial electricity demand grew fastest in states with "
                                     "rapid computing facility growth",
                            "date": "2024-06-28", "url": EIA_NOTE_URL},
    }


PARTS = [("cpi_electricity", build_cpi), ("commercial_sales", build_sales)]


def build() -> dict:
    prev = {}
    f = REPO / OUT
    if f.exists():
        try:
            prev = json.loads(f.read_text()).get("charts", {})
        except Exception:  # noqa: BLE001 — an unreadable old file is the same as none
            prev = {}
    charts, warnings = {}, []
    for name, fn in PARTS:
        try:
            got = fn()
            old = prev.get(name)
            if old and old.get("data") and got["data"][-1]["date"] < old["data"][-1]["date"]:
                raise RuntimeError("the fetch ends earlier than the data already published")
            charts[name] = got
        except Exception as e:  # noqa: BLE001 — carried forward and reported, or raised below
            if name in prev:
                charts[name] = prev[name]
                if "bases" not in charts[name]:      # a block published before the benchmarks were added
                    d = charts[name]["data"]
                    charts[name]["bases"] = _cpi_bases(d) if name == "cpi_electricity" \
                        else _sales_bases(d, charts[name]["columns"])
                warnings.append(f"{name}: not refreshed ({e}); showing data through "
                                f"{prev[name].get('through', 'the last good run')}.")
            else:
                raise RuntimeError(f"{name}: {e} — and nothing published to carry forward") from e
    return {
        "meta": {
            "built": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "warnings": warnings,
            "sources": [
                {"name": "Bureau of Labor Statistics, Consumer Price Index",
                 "url": "https://www.bls.gov/cpi/"},
                {"name": "U.S. Energy Information Administration, Electricity Data Browser "
                         "(forms EIA-861 and EIA-861M)",
                 "url": "https://www.eia.gov/electricity/data/browser/"},
            ],
        },
        "charts": charts,
    }


def _same_but_built(a: dict, b: dict) -> bool:
    return a.get("charts") == b.get("charts") and \
        a.get("meta", {}).get("warnings") == b.get("meta", {}).get("warnings")


if __name__ == "__main__":
    obj = build()
    for k, c in obj["charts"].items():
        print(f"{k}: {len(c['data'])} months through {c['through']}  latest {c['data'][-1]}")
    for w in obj["meta"]["warnings"]:
        print("WARNING", w)
    if "--check" in sys.argv:
        sys.exit(0)
    out = REPO / OUT
    if out.exists() and _same_but_built(json.loads(out.read_text()), obj):
        print("nothing new; file left as it was")
        sys.exit(0)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")
    print("wrote", out)
