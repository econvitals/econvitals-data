#!/usr/bin/env python3
"""build_all.py — the daily run of the AI Monitor's data files (lab/ai-monitor/*.json).

The page (econvitals.org/lab/ai-monitor/) reads one file per tab. Five of them are fetched, each by
its own module in `parts/`, and this program runs those five in a fixed order (no part reads another
part's file, so the order is only for a steady log):

    part       writes                         needs
    markets    lab/ai-monitor/markets.json    `requests`; BEA_API_KEY (the stock-market-value series
                                              is the Federal Reserve's Z.1 over BEA's GDP)
    workers    lab/ai-monitor/jobs.json       nothing (adds Indeed's tracker to the survey file the
                                              monthly Mac step commits; never changes the survey part)
    invest     lab/ai-monitor/invest.json     EIA_API_KEY
    prod       lab/ai-monitor/prod.json       `requests`; no key
    booms      lab/ai-monitor/booms.json      `xlrd` (Shiller's .xls); no key

The Overview tab has no file and no part: since 2026-12-10 it draws the other tabs' own charts
(overview.json and parts/overview.py were retired that day; they are in git history).

It never touches the files that have no part: evidence.json, forecasts.json, voices.json,
trackers.json (hand-checked content) and roundup.json / roundup/ (a separate weekly job).

What it promises
  * One part failing never stops the others. A part that raises (or cannot be imported, or runs
    past its time limit) is reported FAILED and its published file is left exactly as it was.
  * A file is rewritten only when its content changed apart from the build stamp (`meta.built`),
    so a day on which nothing moved makes no commit.
  * Every file is checked to be strict JSON (no NaN) BEFORE it replaces the published one.
  * One summary line per part:
        built            the file was rewritten with new content
        unchanged        the part ran and nothing moved; the file was not touched
        carried forward  the part ran, but one or more of its sources failed and the last
                         published figures stand in for them (the reasons are in the file's
                         meta.warnings, which the page shows); says whether the file was rewritten
        FAILED           the part produced nothing; the reason follows
  * Exit 0 unless EVERY part failed (exit 1) or a file on disk is not valid JSON (exit 2).
    `--strict` also exits 1 when any single part FAILED.

    python builders/ai-monitor/build_all.py                  # the daily run
    python builders/ai-monitor/build_all.py --only markets   # one part (repeat --only for more)
    python builders/ai-monitor/build_all.py --check          # build everything, write nothing
    python builders/ai-monitor/build_all.py --site ../site   # also copy the five files into a site
                                                             # checkout's lab/ai-monitor/ (its fallback copies)
    python builders/ai-monitor/build_all.py --only prod --site ../site   # with --only, copies ONLY that
                                                             # part's file (the others are left alone)

Keys come from the environment (repository secrets in the Action); for a run on a Mac the parts
that need one also read ~/.config/macro-dashboard/.env themselves. No key is ever printed.
"""
from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import os
import re
import signal
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
PARTS_DIR = HERE / "parts"

# Fixed order. `indent` is how each part's own command writes its file, kept so a
# hand run of a part and the daily run produce the same bytes.
PARTS = [
    {"name": "markets", "indent": None},
    {"name": "workers", "indent": None},
    {"name": "invest", "indent": None},
    {"name": "prod", "indent": 1},
    {"name": "booms", "indent": None},
]
NAMES = [p["name"] for p in PARTS]
PART_LIMIT_S = 15 * 60          # one part may not hold the run longer than this
STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?Z")
CARRY_WORDS = re.compile(r"carried|not refreshed|not rebuilt|could not be read|last published|last ones fetched", re.I)


class PartTimeout(Exception):
    pass


def _alarm(signum, frame):  # noqa: ARG001
    raise PartTimeout(f"still running after {PART_LIMIT_S // 60} minutes")


def load_part(name: str):
    spec = importlib.util.spec_from_file_location(f"aim_part_{name}", PARTS_DIR / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if not hasattr(mod, "OUT") or not callable(getattr(mod, "build", None)):
        raise RuntimeError("the part has no OUT or no build()")
    return mod


def without_stamp(obj):
    """The object with its build stamp removed: what counts as content."""
    o = copy.deepcopy(obj)
    if isinstance(o, dict) and isinstance(o.get("meta"), dict):
        o["meta"].pop("built", None)
        # A carried-forward warning may quote the stamp of the file it carried from ("the file built
        # 2026-12-09T03:37:26Z"). Rewriting the file moves that stamp, so without this a part with
        # one failing source would make a commit every day of the outage.
        if isinstance(o["meta"].get("warnings"), list):
            o["meta"]["warnings"] = [STAMP.sub("<stamp>", w) if isinstance(w, str) else w
                                     for w in o["meta"]["warnings"]]
    return o


def dumps(obj, indent) -> str:
    # allow_nan=False: Python would happily write NaN, which no browser can read.
    if indent is None:
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"
    return json.dumps(obj, ensure_ascii=False, indent=indent, allow_nan=False) + "\n"


def carried_notes(obj) -> list[str]:
    """The warnings that say a source failed and older figures stand in for it."""
    meta = obj.get("meta", {}) if isinstance(obj, dict) else {}
    notes = [w for w in meta.get("warnings") or [] if isinstance(w, str) and CARRY_WORDS.search(w)]
    if not notes and meta.get("carried"):
        notes = [f"sections carried forward: {', '.join(map(str, meta['carried']))}"]
    if not notes and any(isinstance(r, dict) and r.get("carried") for r in obj.get("rows") or []):
        notes = ["one or more rows carried forward"]
    return notes


def reason(e: BaseException) -> str:
    text = " ".join(str(e).split()) or type(e).__name__
    return f"{type(e).__name__}: {text}"[:400]


def run_part(part: dict, write: bool) -> dict:
    name = part["name"]
    res = {"part": name, "status": "FAILED", "detail": "", "warnings": [], "secs": 0.0, "out": None, "wrote": False}
    t0 = time.time()
    use_alarm = hasattr(signal, "SIGALRM")
    try:
        if use_alarm:
            signal.signal(signal.SIGALRM, _alarm)
            signal.alarm(PART_LIMIT_S)
        mod = load_part(name)
        res["out"] = mod.OUT
        path = REPO / mod.OUT
        old_text = path.read_text(encoding="utf-8") if path.exists() else None
        try:
            old = json.loads(old_text) if old_text is not None else None
        except ValueError:
            old = None                                # an unreadable published file is replaced
        obj = mod.build()
        if not isinstance(obj, dict) or not obj:
            raise RuntimeError("build() returned nothing")
        text = dumps(obj, part["indent"])             # raises on NaN / anything not JSON
        json.loads(text)
        res["warnings"] = [w for w in (obj.get("meta", {}).get("warnings") or []) if isinstance(w, str)]
        carried = carried_notes(obj)
        changed = old is None or without_stamp(old) != without_stamp(obj)
        if changed and write:
            tmp = path.with_suffix(path.suffix + ".tmp")
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, path)
            res["wrote"] = True
        size = f"{len(text.encode('utf-8')) / 1024:.0f} KB"
        if carried:
            res["status"] = "carried forward"
            res["detail"] = (("file rewritten" if res["wrote"] else "would rewrite the file" if changed else "file not touched")
                             + f", {size}; " + " | ".join(carried))
        elif changed:
            res["status"] = "built"
            res["detail"] = size if write else f"{size} (check only: nothing written)"
        else:
            res["status"] = "unchanged"
            res["detail"] = "nothing moved; file not touched"
    except BaseException as e:  # noqa: BLE001 — a part may raise anything, or call sys.exit
        if isinstance(e, KeyboardInterrupt):
            raise
        res["status"] = "FAILED"
        res["detail"] = reason(e) + " — the published file is left as it was"
    finally:
        if use_alarm:
            signal.alarm(0)
        res["secs"] = time.time() - t0
    return res


def all_outputs(names=None) -> list[Path]:
    """The files the parts write; with `names`, only those parts' files."""
    outs = []
    for p in PARTS:
        if names is not None and p["name"] not in names:
            continue
        try:
            src = (PARTS_DIR / f"{p['name']}.py").read_text(encoding="utf-8")
            m = re.search(r'^OUT\s*=\s*"([^"]+)"', src, re.M)
            if m:
                outs.append(REPO / m.group(1))
        except OSError:
            pass
    return outs


def invalid_files() -> list[str]:
    bad = []
    for f in all_outputs():
        if not f.exists():
            continue
        try:
            json.loads(f.read_text(encoding="utf-8"),
                       parse_constant=lambda c: (_ for _ in ()).throw(ValueError(f"{c} is not JSON")))
        except ValueError as e:
            bad.append(f"{f.relative_to(REPO)}: {e}")
    return bad


def copy_to_site(site: Path, names) -> None:
    """Copy the files of the parts this run was asked for (all five without --only) — never another
    part's file, which someone else may be working on in that site checkout."""
    for f in all_outputs(names):
        if not f.exists():
            continue
        dest = site / f.relative_to(REPO)
        data = f.read_bytes()
        if dest.exists() and dest.read_bytes() == data:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        print(f"copied to {dest}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Run the AI Monitor's five data parts.")
    ap.add_argument("--only", action="append", choices=NAMES, metavar="PART",
                    help=f"run only this part (repeatable): {', '.join(NAMES)}")
    ap.add_argument("--check", action="store_true", help="build, report, write nothing")
    ap.add_argument("--strict", action="store_true", help="exit 1 when any part FAILED")
    ap.add_argument("--site", type=Path, help="also copy the files of the parts run (all five without --only) into this site checkout")
    a = ap.parse_args(argv)

    todo = [p for p in PARTS if not a.only or p["name"] in a.only]
    results, t0 = [], time.time()
    for part in todo:
        print(f"── {part['name']} …", flush=True)
        r = run_part(part, write=not a.check)
        results.append(r)
        print(f"{r['part']:9s} {r['status']:16s} {r['secs']:6.1f}s  {r['detail']}", flush=True)
        for w in r["warnings"]:
            print(f"          warning: {w}", flush=True)

    total = time.time() - t0
    print("\n══ AI Monitor data run" + (" (check only)" if a.check else "") + f": {total:.0f}s")
    for r in results:
        print(f"{r['part']:9s} {r['status']:16s} {r['secs']:6.1f}s  {r['detail']}")
    failed = [r for r in results if r["status"] == "FAILED"]
    carried = [r for r in results if r["status"] == "carried forward"]
    wrote = [r["out"] for r in results if r["wrote"]]
    print(f"files rewritten: {', '.join(wrote) if wrote else 'none'}")

    if os.environ.get("GITHUB_ACTIONS"):              # show the trouble on the run's own page
        for r in failed:
            print(f"::error title=AI Monitor: {r['part']} FAILED::{r['detail']}")
        for r in carried:
            print(f"::warning title=AI Monitor: {r['part']} carried forward::{r['detail']}")
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as f:
                f.write("| Part | Result | Seconds | Detail |\n|:---:|:---:|:---:|:---:|\n")
                for r in results:
                    f.write(f"| {r['part']} | {r['status']} | {r['secs']:.0f} | {r['detail'].replace('|', '/')} |\n")

    bad = invalid_files()
    for b in bad:
        print(f"NOT VALID JSON: {b}", file=sys.stderr)
    if a.site and not a.check and not bad:
        copy_to_site(a.site, [p["name"] for p in todo])
    if bad:
        return 2
    if results and len(failed) == len(results):
        print("every part failed", file=sys.stderr)
        return 1
    if a.strict and failed:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
