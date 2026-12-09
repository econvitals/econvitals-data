#!/usr/bin/env python3
"""workers.py — the daily part of the AI Monitor's Jobs tab file (lab/ai-monitor/jobs.json).

jobs.json has two layers, and this part owns only the second:

  1. THE SURVEY MEASURES (meta, charts, young, young_summary, base2019, dated) — built from Current
     Population Survey microdata on a Mac, monthly, by econvitals/site
     `lab/ai-monitor/pipeline/build_jobs.py` (it needs the IPUMS microdata cache and pandas, so it
     cannot run here). This part never changes them: it carries them forward byte for byte.
     Since 2026-12-09 that layer holds the young-worker figures on both of the page's benchmarks:
     November 2022 at the top level, as before, and the 2019 average under `base2019`.
  2. `postings` — Indeed Hiring Lab's AI tracker (the share of U.S. job postings that mention AI),
     read from Indeed's own public repository (CC BY 4.0), reduced to the last reading of each
     month, in the shape of the site's chart files. (The repository's README also describes a
     generative-AI file; on 2026-12-08 only AI_posting.csv was there.)

House pattern (builders/README.md): standard library only; a failed fetch carries the previous
`postings` block forward and says so in `meta.warnings`; with no previous block to carry, the run
fails. A survey layer more than 75 days behind today is also named in `meta.warnings`, because
that is the one way the monthly Mac step can be seen to have stopped from here.

    python builders/ai-monitor/parts/workers.py          # rebuild lab/ai-monitor/jobs.json in place
"""
import csv
import datetime
import io
import json
import urllib.request
from pathlib import Path

OUT = "lab/ai-monitor/jobs.json"
ROOT = Path(__file__).resolve().parents[3]
BASE = "https://raw.githubusercontent.com/hiring-lab/ai-tracker/main/"
FILE = "AI_posting.csv"
SOURCE = "Indeed Hiring Lab, AI Tracker (CC BY 4.0)."
SOURCE_URL = "https://github.com/hiring-lab/ai-tracker"
PART_WARN = "Indeed"          # warnings this part owns start with this word
SURVEY_WARN = "The survey measures"


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "econvitals-data builder"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode("utf-8-sig")


def _us_month_ends(text):
    """{'YYYY-MM': (date, value)} — the last U.S. reading of each month."""
    out = {}
    for row in csv.reader(io.StringIO(text)):
        if len(row) >= 3 and row[1] == "US":
            try:
                v = float(row[2])
            except ValueError:
                continue
            d = row[0][:10]
            if d[:7] not in out or d > out[d[:7]][0]:
                out[d[:7]] = (d, v)
    if len(out) < 24:
        raise RuntimeError(f"only {len(out)} months of U.S. rows")
    return out


def indeed():
    ai = _us_month_ends(_get(BASE + FILE))
    rows, latest = [], {}
    for ym in sorted(ai):
        d, v = ai[ym]
        rows.append({"date": d, "ai": round(v, 2)})
        latest["ai"] = {"date": d, "value": round(v, 2)}
    return {
        "slug": "ai-monitor-indeed-ai-postings",
        "title": "Job Postings That Mention AI",
        "type": "line", "freq": "monthly", "start_date": "2019-01-01",
        "units": "Percent of U.S. job postings on Indeed, seven-day average, last reading of each month",
        "source": SOURCE, "sourceUrl": SOURCE_URL,
        "note": ("The share of U.S. postings on Indeed with keywords tied to AI, such as “machine learning”, "
                 "“data science” and “artificial intelligence”. A posting that mentions AI is a job that "
                 "asks for it, not a job lost to it."),
        "series": [{"col": "ai", "label": "Mention AI", "style": "solid"}],
        "refs": [], "date_col": "date", "columns": ["ai"], "data": rows, "latest": latest,
    }


def build(today=None):
    path = ROOT / OUT
    if not path.exists():
        raise RuntimeError(f"{OUT} is missing: the survey layer is built by the site repo's "
                           "lab/ai-monitor/pipeline/build_jobs.py and must be committed first")
    doc = json.loads(path.read_text())
    meta = doc.setdefault("meta", {})
    warnings = [w for w in meta.get("warnings", [])
                if not (w.startswith(PART_WARN) or w.startswith(SURVEY_WARN))]
    try:
        doc["postings"] = {"indeed_ai": indeed()}
    except Exception as e:                       # carry the last good block forward, and say so
        if "postings" not in doc:
            raise
        last = doc["postings"]["indeed_ai"]["latest"]["ai"]["date"]
        warnings.append(f"Indeed’s AI tracker could not be read; the figures shown are the last ones fetched (through {last}). [{type(e).__name__}]")
    today = today or datetime.date.today()
    try:
        y, m = (int(x) for x in meta["as_of"].split("-"))
        if (today - datetime.date(y, m, 1)).days > 75 + 30:
            warnings.append(f"{SURVEY_WARN} have not been rebuilt since the survey for {meta.get('as_of_label', meta['as_of'])}.")
    except (KeyError, ValueError):
        raise RuntimeError("jobs.json has no meta.as_of: the survey layer is malformed")
    meta["warnings"] = warnings
    return doc


if __name__ == "__main__":
    out = build()
    (ROOT / OUT).write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")) + "\n")
    p = out["postings"]["indeed_ai"]["latest"]
    print(f"wrote {OUT}: Indeed AI share {p['ai']['value']}% ({p['ai']['date']}); "
          f"survey through {out['meta']['as_of_label']}; warnings: {out['meta']['warnings'] or 'none'}")
