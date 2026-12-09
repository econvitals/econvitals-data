#!/usr/bin/env python3
"""build.py — the data behind the Industries tab of Economy vs. Trend (econvitals.org/tools/trend-gaps).

Writes `tools/trend-gaps/industries.json` in this repo: monthly jobs, not seasonally adjusted, for
the 542 most detailed private industries BLS publishes in the Current Employment Statistics (CES)
that do not overlap, and for total private (series 05000000), from January 1990; each industry's two AI-exposure
scores; and the membership of the groups the tab offers. The page (econvitals/site,
`tools/trend-gaps/industries.js` on `industries-engine.js`) reads that file and fits every trend
itself, in the browser.

WHEN IT RUNS. A GitHub Actions cron (`.github/workflows/trend-gaps-industries.yml`), twice a day.
BLS republishes its CES flat files with each monthly jobs report, so a run first reads the file
listing at download.bls.gov and stops when nothing there is newer than the files the published
data were built from. Only a new release costs the download (about 80 MB; never api.bls.gov, whose
daily quota is shared). Detailed industries run a month behind the headline: the report for
November carries them through October.

The method and the groups are the ones behind Jason Furman's Occasional Post on job dispersion
(December 2026), ported from the research code behind it.

NO JOB COUNTS TWICE. Four BLS series that pass the leaf rule are subtotals whose pieces are also on
the list (`OVERLAP_DROP` below, each with its reason). They are dropped, as the post does; no
"subtotal minus pieces" remainder is built. And the rule is general as well as listed:
`overlaps()` reads EVERY NAICS code in every kept industry's label and fails the run when two kept
industries share ground, so a fifth overlap at a future BLS reclassification stops the build
instead of being published.

TWO INPUTS, beside this file:
  ces-nsa-through-2026-09.csv.gz   the September 2026 vintage of the BLS data (the CES flat files
        as first downloaded for the post, detailed industries through September 2026). FROZEN,
        byte for byte: it still carries the four dropped series as columns, which this file and the
        test simply do not read. The same file is the fixture of econvitals/site
        `scripts/test-trend-industries.mjs`.
  exposure.csv                     the 542 industries with their two exposure scores (`gpt_beta`:
        Eloundou, Manning, Mishkin and Rock 2023 task ratings aggregated with the OEWS May 2024
        staffing patterns; `lm_aiie`: Felten, Raj and Seamans language-model industry exposure,
        crosswalked to NAICS 2022).

THE POST'S METHOD IS ASSERTED ON EVERY RUN (`POST` below: the post's method and groups, on the
frozen September vintage), so a change to the method that moves a number fails the run whatever
month BLS is on. (The post itself now prints October 2026; those numbers are in the README of the
page and were checked against this builder's output when the four series were dropped.) The page's own
arithmetic is held to the same numbers by the site's test.

A FAILED FETCH IS A FAILED RUN. A download error, a list of industries that no longer matches
exposure.csv, a hole in the panel, a value that is not positive, or files that end EARLIER than
the data already published all exit nonzero and leave the published file exactly as it was.

    python builders/trend-gaps-industries/build.py              # what the Action runs
    python builders/trend-gaps-industries/build.py --force      # rebuild though BLS shows nothing new
    python builders/trend-gaps-industries/build.py --frozen --out /tmp/x.json   # the post's vintage, no network
    python builders/trend-gaps-industries/build.py --cache DIR  # keep the downloaded files (--no-download reuses them)
"""
from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import re
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
FROZEN = HERE / "ces-nsa-through-2026-09.csv.gz"
EXPOSURE = HERE / "exposure.csv"
OUT = REPO / "tools" / "trend-gaps" / "industries.json"
TOTAL = "05000000"          # total private
FIRST = "1990-01"           # every one of the industries has data from here
BLS = "https://download.bls.gov/pub/time.series/ce/"
UA = "Econvitals (econvitals.org) feedback@econvitals.org"

# BLS subtotals that pass the leaf rule although their pieces are also on the list: the leaf rule reads
# only the FIRST NAICS code of a label, and each of these lists several. All four are dropped, as in the
# post and its public replication code (code/frozen.py OVERLAP_DROP), so that no job counts twice. No
# "subtotal minus pieces" remainder is built: those are small, noisy and not published by BLS.
# (Jason, 2026-12-09.)  A NEW overlap is not added here quietly: overlaps() stops the build on it.
OVERLAP_DROP = {     # CES code: (BLS's NAICS label, BLS's name)
    # 3361, 3362 and every 3363x parts series are leaves too — a pure duplicate
    "31336001": ("3361,2,3", "Motor vehicles and parts"),
    # holds 42459991 (459991)
    "42459990": ("45993,9", "Manufactured (mobile) home dealers and all other miscellaneous retailers"),
    # holds 60561499 (561499)
    "60561490": ("56145,9", "Repossession, court reporting, stenotype, and other business support services and credit bureaus"),
    # holds 65611691 (611691) and 65611699 (611699)
    "65611690": ("61163,9", "Private language schools and all other private schools and instruction"),
}

# BLS supersectors (the first two digits of a CES industry code), private only.
SECTORS = [
    ("10", "Mining and logging"), ("20", "Construction"), ("31", "Durable goods manufacturing"),
    ("32", "Nondurable goods manufacturing"), ("41", "Wholesale trade"), ("42", "Retail trade"),
    ("43", "Transportation and warehousing"), ("44", "Utilities"), ("50", "Information"),
    ("55", "Financial activities"), ("60", "Professional and business services"),
    ("65", "Private education and health services"), ("70", "Leisure and hospitality"),
    ("80", "Other services"),
]

# ── the post's method on the frozen September vintage (July–September 2026; trend March 2015–February
#    2020; relative to total private; 3-month average; weights = 12-month average employment to
#    September 2026), on the 542 industries that do not overlap. These moved once, on 2026-12-09, when
#    the four subtotals of OVERLAP_DROP left the list (the 546-industry numbers were -3.8/+4.0 for the
#    heavily exposed, 58 Felten industries and 46 "other" at -1.6/+2.6). ─────────────────────────────
POST = {
    "asof": "2026-09", "ref": "2022-11", "fit": ["2015-03", "2020-02"],
    # group: [gap now, gap in November 2022, industries, jobs (thousands)]
    "groups": {
        "gpt10": [-3.9, 4.1, 55, 13489], "gpt5": [-10.6, 6.3, 5, 3028], "fel10": [-1.8, 2.9, 57, 16811],
        "goldman": [-7.7, 6.1, 14, 3013], "tech": [-9.4, 7.9, 9, 3745], "rest": [-1.7, 2.7, 46, 9744],
    },
    "booms": 33, "busts": 24, "cutoff": 25, "n": 542,
    # the count chart: [at least 25% above, at least 25% below], all industries and the 55
    "count_peak": {"2026-09": [33, 24], "2026-09/gpt10": [6, 4]},
    # the rolling trend (the five years ending 81 months before each date)
    "count_rolling": {"2026-09": [33, 22], "2026-08": [31, 24], "2001-09": [72, 33], "2026-09/gpt10": [5, 4]},
}


# ── BLS flat files (code/build_panel.py and code/gaps.py of the research folder) ────────────────
def _get(name: str) -> bytes:
    """One file from BLS's flat-file site, tried three times."""
    err = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(BLS + name, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=180) as r:
                return r.read()
        except Exception as e:      # noqa: BLE001 — any failure is retried, then reported
            err = e
            time.sleep(5 * (attempt + 1))
    raise SystemExit(f"build: could not fetch {BLS + name}: {err}")


def bls_listing() -> tuple[list[str], str | None]:
    """(the all-employee files BLS lists, the newest 'last modified' among them and ce.industry).

    The stamp is the time BLS's own listing prints (Eastern), as 2026-12-04T08:30. None when the
    listing no longer reads the way this expects — then every run downloads, and only a real
    change in the numbers is published."""
    html = _get("").decode("utf-8", "replace")
    files = sorted(set(re.findall(r"ce\.data\.[0-9]+[a-z]*\.[A-Za-z]+\.Employment", html)))
    if len(files) < 15:
        raise SystemExit(f"build: BLS's listing shows only {len(files)} employment files; expected about 18")
    want, stamps = set(files) | {"ce.industry"}, {}
    for m in re.finditer(r"(\d{1,2})/(\d{1,2})/(\d{4})\s+(\d{1,2}):(\d{2})\s+(AM|PM)\s+\d+\s+<A HREF=\"[^\"]*/(ce\.[^\"/]+)\"", html, flags=re.I):
        mo, d, y, h, mi, ap, name = m.groups()
        if name in want:
            stamps[name] = f"{y}-{int(mo):02d}-{int(d):02d}T{int(h) % 12 + (12 if ap.upper() == 'PM' else 0):02d}:{mi}"
    return files, (max(stamps.values()) if set(stamps) == want else None)


def fetch_flat(cache: Path, files: list[str]) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    for name in ["ce.industry"] + files:
        (cache / name).write_bytes(_get(name))
        print("  fetched", name, flush=True)


def _tok(c):
    """The clean NAICS code of an industry, or None for a BLS split or alternative aggregate."""
    if not isinstance(c, str) or "part" in c or c.strip() == "-":
        return None
    m = re.match(r"\s*(\d+)", c)
    return m.group(1) if m else None


def naics_codes(code: str) -> list[str]:
    """Every NAICS code a BLS code string covers: '51314,9' is 51314 and 51319, '721310,199' is 721310
    and 721199, '332200;991,9' is 332200, 332991 and 332999, '336111,2-9' runs 336111 to 336119. Each
    piece after the first replaces the last digits of the code before it."""
    out: list[str] = []
    for part in re.split(r"[;,]", code):
        part = part.strip()
        if not out:
            out.append(part)
            continue
        m = re.fullmatch(r"(\d+)-(\d+)", part)
        for piece in ([str(v).zfill(len(m.group(1))) for v in range(int(m.group(1)), int(m.group(2)) + 1)] if m else [part]):
            out.append(out[-1][:len(out[-1]) - len(piece)] + piece)
    return out


def panel_from_flat(d: Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(panel, industries): NSA all-employee counts, thousands, date x industry code (text)."""
    ind = pd.read_csv(d / "ce.industry", sep="\t", dtype=str)
    ind.columns = [c.strip() for c in ind.columns]
    ind = ind.apply(lambda c: c.str.strip())
    ind["sort_sequence"] = ind["sort_sequence"].astype(int)
    ind = ind.sort_values("sort_sequence").reset_index(drop=True)
    frames = []
    for f in sorted(d.glob("ce.data.*Employment")):
        df = pd.read_csv(f, sep="\t", dtype=str)
        df.columns = [c.strip() for c in df.columns]
        df = df.apply(lambda c: c.str.strip())
        df = df[(df.series_id.str[11:13] == "01") & (df.series_id.str[2] == "U")]
        frames.append(df[df.period.str.match(r"M(0[1-9]|1[0-2])")])
    raw = pd.concat(frames).drop_duplicates(["series_id", "year", "period"])
    raw["month"] = raw.year + "-" + raw.period.str[1:]
    raw["value"] = pd.to_numeric(raw.value, errors="coerce")
    raw["industry_code"] = raw.series_id.str[3:11]
    panel = raw.pivot_table(index="month", columns="industry_code", values="value").sort_index()
    ind = ind[ind.industry_code.isin(panel.columns)].reset_index(drop=True)
    ind["supersector"] = ind.industry_code.str[:2]
    return panel, ind


def leaf_candidates(ind: pd.DataFrame) -> list[str]:
    """The LEAF rule: an industry with a clean NAICS code that no other published industry refines.
    It reads only the first code of a label, which is why OVERLAP_DROP and overlaps() follow it.
    Plain lists on purpose: what pandas hands a function for a missing value differs by version."""
    toks = [_tok(c) for c in ind.naics_code.tolist()]
    known = [t for t in toks if t]
    aggregate = ("90", "00", "05", "06", "07", "08")
    return [code for code, t, ss in zip(ind.industry_code.tolist(), toks, ind.supersector.tolist())
            if t and ss not in aggregate and not any(o != t and o.startswith(t) for o in known)]


def overlaps(codes: list[str], labels: list[str]) -> list[str]:
    """Every pair of industries on a list that share ground, in words: one whose NAICS label names a
    code that another's label names too, or that another refines ('45993,9' covers 45999, which
    459991 refines). Every code of every label is read (naics_codes), not just the first. An empty
    list is the only acceptable answer for the industries the page shows."""
    covers = [(c, lab.strip(), naics_codes(lab.strip())) for c, lab in zip(codes, labels)]
    out = []
    for i, (ca, la, xa) in enumerate(covers):
        for cb, lb, xb in covers[i + 1:]:
            hit = sorted({f"{a} ⊇ {b}" for a in xa for b in xb if b.startswith(a)}
                         | {f"{b} ⊇ {a}" for a in xa for b in xb if a.startswith(b)})
            if hit:
                out.append(f"{ca} ({la}) and {cb} ({lb}): {', '.join(hit)}")
    return out


def leaf_codes(ind: pd.DataFrame) -> list[str]:
    """The industries the page shows: the leaf rule, less the four listed subtotals — and a hard stop
    if anything else on the list overlaps (a fifth subtotal, or a listed one BLS has since changed)."""
    cand = leaf_candidates(ind)
    label = dict(zip(ind.industry_code.tolist(), ind.naics_code.tolist()))
    name = dict(zip(ind.industry_code.tolist(), ind.industry_name.tolist()))
    for code, (lab, _) in OVERLAP_DROP.items():
        if code not in cand:
            raise SystemExit(f"build: {code}, on the list of subtotals to drop, is no longer among BLS's detailed industries. "
                             "BLS reclassified something: review OVERLAP_DROP before this can publish.")
        if label[code].strip() != lab:
            raise SystemExit(f"build: {code} ({name[code]}) now carries the NAICS label {label[code].strip()!r}, not {lab!r}. "
                             "Review OVERLAP_DROP before this can publish.")
        if not overlaps([code] + [c for c in cand if c not in OVERLAP_DROP], [lab] + [label[c] for c in cand if c not in OVERLAP_DROP]):
            raise SystemExit(f"build: {code} ({name[code]}) no longer overlaps any other detailed industry, so dropping it "
                             "would lose jobs. Review OVERLAP_DROP before this can publish.")
    leaves = [c for c in cand if c not in OVERLAP_DROP]
    both = overlaps(leaves, [label[c] for c in leaves])
    if both:
        raise SystemExit("build: detailed industries that overlap, so some jobs would count twice —\n  " + "\n  ".join(both)
                         + "\nBLS publishes a subtotal beside its pieces here. Decide which series to drop, add it to "
                           "OVERLAP_DROP with its reason, rebuild exposure.csv, and tell Jason: nothing is published until then.")
    return leaves


# ── the method (code/gaps.py) ───────────────────────────────────────────────────────────────────
class Panel:
    def __init__(self, df: pd.DataFrame, codes: list[str]):
        self.months = list(df.index)
        self.pos = {m: i for i, m in enumerate(self.months)}
        self.codes = codes
        self.level = df[codes].to_numpy(float)                 # T x N, thousands
        self.log = np.log(self.level)
        self.tot = np.log(df[TOTAL].to_numpy(float))           # T
        self.moy = np.array([int(m[5:7]) for m in self.months])

    def design(self, idx: np.ndarray) -> np.ndarray:
        t = np.asarray(idx, float)
        return np.column_stack([np.ones_like(t), t] + [(self.moy[idx] == m).astype(float) for m in range(2, 13)])

    def gap3(self, s: int, e: int, at: list[int]) -> tuple[np.ndarray, np.ndarray]:
        """Log gap from a trend (line + calendar-month effects) fit over months s..e, averaged over
        the three months ending at each index in `at`: (industries: len(at) x N, total: len(at))."""
        X = self.design(np.arange(s, e + 1))
        Y = np.column_stack([self.log[s:e + 1], self.tot[s:e + 1]])
        B, *_ = np.linalg.lstsq(X, Y, rcond=None)
        out = []
        for a in at:
            idx = np.arange(a - 2, a + 1)
            out.append((np.column_stack([self.log[idx], self.tot[idx]]) - self.design(idx) @ B).mean(axis=0))
        out = np.array(out)
        return out[:, :-1], out[:, -1]

    def weights(self, at: int) -> np.ndarray:
        """Employment, 12-month average ending at index `at`."""
        return self.level[at - 11:at + 1].mean(axis=0)


def pct(x):
    return 100 * (np.exp(x) - 1)


def make_groups(exp: pd.DataFrame) -> list[dict]:
    """The groups of the post (code/group_placebo.py GROUPS, code/r9_new_charts.py)."""
    exp = exp.set_index("industry_code")
    tok = exp.naics_code.map(_tok).astype(str)
    g55 = exp.index[exp.gpt_beta >= exp.gpt_beta.quantile(0.9)].tolist()
    fel = exp.index[exp.lm_aiie >= exp.lm_aiie.quantile(0.9)].tolist()
    tech = [c for c in g55 if tok[c].startswith(("5132", "5415", "518", "51929", "3341"))]
    groups = [
        ("gpt10", "Heavily AI exposed",
         "The 10 percent of industries most exposed to AI on the GPT measure.", g55),
        ("gpt5", "Extremely AI exposed",
         "The five industries most exposed to AI on the GPT measure.",
         # a stable sort: four of the five share one score, and an unstable sort orders them differently
         # from one pandas version to the next (the same five either way, but a different file)
         exp.gpt_beta.sort_values(ascending=False, kind="mergesort").index[:5].tolist()),
        ("fel10", "Heavily AI exposed, Felten measure",
         "The 10 percent of industries most exposed on the Felten, Raj and Seamans measure" + (
             f"; ties at the cutoff make it {len(fel)}." if len(fel) > len(g55) else "."),
         fel),
        ("goldman", "Goldman Sachs’s 14 industries",
         "Every detailed industry in the four industry types Goldman Sachs named — call centers, software publishing, management consulting and advertising — taken as NAICS 56142, 5132, 54161 and 5418.",
         [c for c in exp.index if tok[c].startswith(("56142", "5132", "54161", "5418"))]),
        ("tech", "Heavily AI exposed: computer and software",
         "The heavily AI exposed industries in software publishing, computer systems design and related services, data processing and hosting, web search portals and computer manufacturing (NAICS 5132, 5415, 518, 51929 and 3341).",
         tech),
        ("rest", "Heavily AI exposed: all other",
         "The heavily AI exposed industries outside computer and software.", [c for c in g55 if c not in tech]),
        ("low10", "Least AI exposed",
         "The 10 percent of industries least exposed to AI on the GPT measure, as a contrast.",
         exp.index[exp.gpt_beta <= exp.gpt_beta.quantile(0.1)].tolist()),
    ]
    return [dict(id=i, label=lab, desc=d, members=m) for i, lab, d, m in groups]


def post_numbers(P: Panel, groups: list[dict]) -> dict:
    """Everything in POST, recomputed from a panel with the research method."""
    col = {c: i for i, c in enumerate(P.codes)}
    a, r = P.pos[POST["asof"]], P.pos[POST["ref"]]
    s, e = P.pos[POST["fit"][0]], P.pos[POST["fit"][1]]
    g, gt = P.gap3(s, e, [a, r])
    rel = g - gt[:, None]                                       # log gap relative to total private
    w = P.weights(a)
    out = {"groups": {}, "n": int(np.isfinite(rel[0]).sum())}
    members = {G["id"]: [col[c] for c in G["members"]] for G in groups}
    for gid in POST["groups"]:
        k = members[gid]
        now, then = (float(pct((rel[j, k] * w[k]).sum() / w[k].sum())) for j in (0, 1))
        out["groups"][gid] = [round(now, 1), round(then, 1), len(k), int(round(w[k].sum()))]
    relp = pct(rel[0])
    out["booms"], out["busts"] = int((relp >= POST["cutoff"]).sum()), int((relp <= -POST["cutoff"]).sum())
    k55 = members["gpt10"]

    def count(x, k=None):
        x = x if k is None else x[k]
        return [int((x >= POST["cutoff"]).sum()), int((x <= -POST["cutoff"]).sum())]

    out["count_peak"] = {"2026-09": count(relp), "2026-09/gpt10": count(relp, k55)}
    roll = {}
    for key in POST["count_rolling"]:
        t = P.pos[key[:7]]
        gg, ga = P.gap3(t - 81 - 59, t - 81, [t])
        x = pct(gg[0] - ga[0])
        roll[key] = count(x, k55 if key.endswith("/gpt10") else None)
    out["count_rolling"] = roll
    return out


def assert_post(got: dict) -> None:
    bad = []
    for gid, want in POST["groups"].items():
        if got["groups"][gid] != want:
            bad.append(f"{gid}: post {want}, build {got['groups'][gid]}")
    for k in ("booms", "busts", "n"):
        if got[k] != POST[k]:
            bad.append(f"{k}: post {POST[k]}, build {got[k]}")
    for k in ("count_peak", "count_rolling"):
        for key, want in POST[k].items():
            if got[k][key] != want:
                bad.append(f"{k} {key}: post {want}, build {got[k][key]}")
    if bad:
        raise SystemExit("build: the frozen data no longer reproduce the post —\n  " + "\n  ".join(bad)
                         + "\nA change to the method or to the list of industries did this. Fix that; do not edit POST.")


# ── pack ────────────────────────────────────────────────────────────────────────────────────────
def load_frozen() -> pd.DataFrame:
    with gzip.open(FROZEN, "rt") as f:
        return pd.read_csv(f, index_col="month", dtype={"month": str})


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--force", action="store_true", help="rebuild even when BLS's listing shows nothing new")
    ap.add_argument("--frozen", action="store_true", help="pack the post's vintage instead of BLS's current files (no network)")
    ap.add_argument("--cache", metavar="DIR", help="keep the downloaded BLS files in DIR")
    ap.add_argument("--no-download", action="store_true", help="with --cache: use the files already in DIR")
    ap.add_argument("--out", metavar="FILE", default=str(OUT), help="write here instead of tools/trend-gaps/industries.json")
    args = ap.parse_args()

    exp = pd.read_csv(EXPOSURE, dtype={"industry_code": str, "naics_code": str, "supersector": str, "oews_naics": str})
    codes = exp.industry_code.tolist()
    listed = sorted(set(codes) & set(OVERLAP_DROP))
    if listed:
        raise SystemExit(f"build: exposure.csv still lists dropped subtotals {listed}")
    both = overlaps(codes, exp.naics_code.tolist())
    if both:
        raise SystemExit("build: exposure.csv lists industries that overlap, so some jobs would count twice —\n  " + "\n  ".join(both))
    if len(codes) != POST["n"]:
        raise SystemExit(f"build: exposure.csv lists {len(codes)} industries, expected {POST['n']}")
    groups = make_groups(exp)
    sizes = {G["id"]: len(G["members"]) for G in groups}
    want = {"gpt10": 55, "gpt5": 5, "fel10": 57, "goldman": 14, "tech": 9, "rest": 46, "low10": 57}
    if sizes != want:
        raise SystemExit(f"build: group sizes {sizes}, expected {want}")

    # the post's numbers, always on the frozen vintage
    frozen = load_frozen()
    # the frozen file is never rewritten: it holds the industries of exposure.csv plus the four dropped subtotals
    if sorted(frozen.columns) != sorted([TOTAL] + codes + list(OVERLAP_DROP)):
        raise SystemExit("build: the frozen file does not hold exactly the industries of exposure.csv and the four dropped subtotals")
    frozen = frozen[[TOTAL] + codes]
    got = post_numbers(Panel(frozen, codes), groups)
    assert_post(got)
    print("post numbers reproduce on the frozen vintage:", json.dumps(got["groups"]), got["booms"], "booms,", got["busts"], "busts")

    out = Path(args.out)
    try:
        prev = json.loads(out.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        prev = None

    stamp = None
    if args.frozen:
        df, is_frozen = frozen, True
        vintage = "BLS flat files as downloaded for the post of December 2026 (detailed industries through September 2026)"
    else:
        is_frozen = False
        files = None
        if not args.no_download:
            files, stamp = bls_listing()
            if prev and stamp and prev["meta"].get("bls_files") == stamp and not args.force:
                print(f"BLS's files are unchanged since {stamp}: nothing to do (published data run through {prev['last']})")
                return 0
        with tempfile.TemporaryDirectory(prefix="ces-") as tmp:
            cache = Path(args.cache) if args.cache else Path(tmp)
            if files is not None:
                fetch_flat(cache, files)
            panel, ind = panel_from_flat(cache)
        leaves = leaf_codes(ind)
        if sorted(leaves) != sorted(codes):
            extra, gone = sorted(set(leaves) - set(codes)), sorted(set(codes) - set(leaves))
            raise SystemExit(f"build: BLS's list of detailed industries changed — new {extra[:8]}, gone {gone[:8]}. "
                             "exposure.csv must be rebuilt for the new list before this can publish.")
        df = panel.loc[FIRST:, [TOTAL] + codes]
        full = df.notna().all(axis=1)
        df = df.loc[:full[full].index.max()]          # detailed industries run a month behind the headline
        if df.isna().any().any():
            raise SystemExit("build: a month inside the panel is missing for some industry")
        vintage = "BLS flat files" + (f" of {stamp.replace('T', ' ')} Eastern" if stamp else f" as downloaded {dt.date.today().isoformat()}")

    months = list(df.index)
    if months[0] != FIRST or len(months) != (int(months[-1][:4]) - 1990) * 12 + int(months[-1][5:7]):
        raise SystemExit(f"build: the panel is not one row a month from {FIRST} ({months[0]}–{months[-1]}, {len(months)} rows)")
    if not (df.to_numpy(float) > 0).all():
        raise SystemExit("build: a jobs figure that is not positive — the page takes logarithms of every one")
    if prev and not is_frozen and not prev["meta"].get("frozen") and months[-1] < prev["last"]:
        raise SystemExit(f"build: BLS's files end in {months[-1]}, before the published {prev['last']} — not publishing a step backward")
    share = float(df[codes].iloc[-12:].mean().sum() / df[TOTAL].iloc[-12:].mean())
    enc = lambda s: [int(round(v * 10)) for v in s]      # thousands, one decimal -> hundreds of jobs
    doc = {
        "meta": {
            "built": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "frozen": is_frozen, "vintage": vintage, "bls_files": stamp,
            # for the pages' own words, so no count or share is typed there: how many industries, the share of
            # private jobs they hold (12-month average), and the BLS subtotals left out because their pieces are in
            "n": len(codes), "share_private": round(share, 4),
            "dropped": [{"c": c, "n": n.replace("'", "’"), "k": k} for c, (k, n) in OVERLAP_DROP.items()],
            "units": "hundreds of jobs (BLS publishes thousands with one decimal)",
        },
        "first": months[0], "last": months[-1], "months": len(months),
        "total": {"c": TOTAL, "n": "Total private", "v": enc(df[TOTAL])},
        "sectors": SECTORS,
        # n: BLS's name with typographic apostrophes; k: BLS's NAICS code string as printed; kx: every code it covers
        "ind": [dict({"c": r.industry_code, "n": r.industry_name.replace("'", "’"), "k": r.naics_code.strip()},
                     **({"kx": naics_codes(r.naics_code)} if not r.naics_code.strip().isdigit() else {}),
                     **{"s": r.supersector, "g": round(float(r.gpt_beta), 4), "f": round(float(r.lm_aiie), 3), "v": enc(df[r.industry_code])})
                for r in exp.itertuples()],
        "groups": groups,
        "post": POST,
    }
    # The same numbers as last time: leave the file, and the repo, alone. (A new stamp on BLS's files
    # is still recorded, so the next run can stop at the listing instead of downloading again.)
    numbers = lambda d: json.dumps({k: v for k, v in d.items() if k != "meta"}, ensure_ascii=False, sort_keys=True)
    if (prev and numbers(json.loads(json.dumps(doc))) == numbers(prev) and bool(prev["meta"].get("frozen")) == is_frozen
            and (stamp is None or prev["meta"].get("bls_files") == stamp)):
        print(f"nothing changed: the published file already holds these numbers (through {months[-1]})")
        return 0
    text = json.dumps(doc, ensure_ascii=False, separators=(",", ":"))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text + "\n", encoding="utf-8")
    gz = len(gzip.compress(text.encode()))
    print(f"wrote {out}: {len(months)} months ({months[0]} to {months[-1]}), {len(codes)} industries, "
          f"{len(text) / 1e6:.2f} MB ({gz / 1e3:.0f} KB gzipped), {100 * share:.1f}% of private jobs; {vintage}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
