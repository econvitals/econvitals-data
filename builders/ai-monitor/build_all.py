#!/usr/bin/env python3
"""build_all.py — the daily run of the AI Monitor's data files (lab/ai-monitor/*.json).

The page (econvitals.org/tools/ai-monitor/) reads one file per tab or section. Seven of them are fetched,
each by its own module in `parts/`, and this program runs those seven in a fixed order (no part reads
another part's file, so the order is only for a steady log):

    part       writes                         needs
    markets    lab/ai-monitor/markets.json    `requests`; BEA_API_KEY (the stock-market-value series
               and, for the standalone          is the Federal Reserve's Z.1 over BEA's GDP)
               required-revenue calculator,
               lab/ai-monitor-future/revenue.json
    workers    lab/ai-monitor/jobs.json       nothing (adds Indeed's tracker to the survey file the
                                              monthly Mac step commits; never changes the survey part)
    invest     lab/ai-monitor/invest.json     nothing (BEA's quarterly flat file; no key)
    prod       lab/ai-monitor/prod.json       `requests`; no key
    use        lab/ai-monitor/use.json        `requests`; no key (“Who is using AI”, on the Overview)
    booms      lab/ai-monitor/booms.json      `xlrd` (Shiller's .xls); no key
    claims     lab/ai-monitor/claims.json     nothing (the California Policy Lab's monthly workbook, read with
                                              the standard library; Jobs → Other; added 2026-12-13)

The Overview tab has no file and no part of its own: since 2026-12-10 it draws the other tabs' own
charts (overview.json and parts/overview.py were retired that day; they are in git history), and
its “Who is using AI” section reads use.json.

A PART THAT WRITES A SECOND FILE names it in `EXTRA`, beside `OUT` and `build()`:

    OUT = "lab/ai-monitor/markets.json"
    def build() -> dict: ...
    EXTRA = {"lab/ai-monitor-future/revenue.json": calculator}   # calculator(obj) -> dict

Each function in EXTRA is given the object build() just returned and returns the second file's
object. It is checked and written by the same rules as the main file (strict JSON; rewritten only
when its content changed apart from `meta.built`). If it raises, its published file is left as it
was, the part's main file is still written, and the summary line says which file FAILED.

It never touches the files that have no part: evidence.json, forecasts.json, studies.json,
voices.json, trackers.json (hand-checked content) and roundup.json / roundup/ (a separate weekly job).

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
    `--strict` also exits 1 when any single part FAILED or a part's second file failed.

    python builders/ai-monitor/build_all.py                  # the daily run
    python builders/ai-monitor/build_all.py --only markets   # one part (repeat --only for more)
    python builders/ai-monitor/build_all.py --check          # build everything, write nothing
    python builders/ai-monitor/build_all.py --site ../site   # also copy the files into a site
                                                             # checkout's tools/ai-monitor/ (its fallback copies)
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
    {"name": "use", "indent": 1},
    {"name": "booms", "indent": None},
    {"name": "claims", "indent": None},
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
    res = {"part": name, "status": "FAILED", "detail": "", "warnings": [], "secs": 0.0, "out": None, "wrote": False,
           "extra_wrote": [], "extra_failed": []}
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
        # a second file (see EXTRA in the docstring): same rules, and its failure never undoes the main file
        extra = getattr(mod, "EXTRA", None) or {}
        for out2, fn in extra.items():
            try:
                path2 = REPO / out2
                try:
                    old2 = json.loads(path2.read_text(encoding="utf-8")) if path2.exists() else None
                except ValueError:
                    old2 = None
                obj2 = fn(obj)
                if not isinstance(obj2, dict) or not obj2:
                    raise RuntimeError("returned nothing")
                text2 = dumps(obj2, part["indent"])
                json.loads(text2)
                if old2 is None or without_stamp(old2) != without_stamp(obj2):
                    if write:
                        tmp2 = path2.with_suffix(path2.suffix + ".tmp")
                        path2.parent.mkdir(parents=True, exist_ok=True)
                        tmp2.write_text(text2, encoding="utf-8")
                        os.replace(tmp2, path2)
                        res["extra_wrote"].append(out2)
                    res["detail"] += f"; {out2} " + ("rewritten" if write else "would be rewritten")
                else:
                    res["detail"] += f"; {out2} unchanged"
            except Exception as e2:  # noqa: BLE001 — reported; the published second file stands
                res["extra_failed"].append(out2)
                res["detail"] += f"; {out2} FAILED ({reason(e2)}) — left as it was"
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
            # second files: the paths written in the part's EXTRA = {...}, or constants named OUT_<SOMETHING>
            block = re.search(r'^EXTRA\s*=\s*\{(.*?)\}', src, re.M | re.S)
            found = re.findall(r'"([^"\s]+\.json)"', block.group(1)) if block else []
            if block:
                found += re.findall(r'^OUT_[A-Z0-9_]+\s*=\s*"([^"]+\.json)"', src, re.M)
            for rel in dict.fromkeys(found):
                if REPO / rel not in outs:
                    outs.append(REPO / rel)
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
    """Copy the files of the parts this run was asked for (all of them without --only) — never another
    part's file, which someone else may be working on in that site checkout."""
    for f in all_outputs(names):
        if not f.exists():
            continue
        rel = f.relative_to(REPO)
        if rel.parts[:2] == ("lab", "ai-monitor"):        # the page moved to tools/ on 2026-12-10; its
            rel = Path("tools", "ai-monitor", *rel.parts[2:])   # data stayed at lab/ here, its fallback copy did not
        dest = site / rel
        data = f.read_bytes()
        if dest.exists() and dest.read_bytes() == data:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        print(f"copied to {dest}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Run the AI Monitor's data parts.")
    ap.add_argument("--only", action="append", choices=NAMES, metavar="PART",
                    help=f"run only this part (repeatable): {', '.join(NAMES)}")
    ap.add_argument("--check", action="store_true", help="build, report, write nothing")
    ap.add_argument("--strict", action="store_true", help="exit 1 when any part FAILED")
    ap.add_argument("--site", type=Path, help="also copy the files of the parts run (all of them without --only) into this site checkout")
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
    wrote = [r["out"] for r in results if r["wrote"]] + [x for r in results for x in r["extra_wrote"]]
    extra_failed = [(r["part"], x) for r in results for x in r["extra_failed"]]
    print(f"files rewritten: {', '.join(wrote) if wrote else 'none'}")

    if os.environ.get("GITHUB_ACTIONS"):              # show the trouble on the run's own page
        for r in failed:
            print(f"::error title=AI Monitor: {r['part']} FAILED::{r['detail']}")
        for r in carried:
            print(f"::warning title=AI Monitor: {r['part']} carried forward::{r['detail']}")
        for part, x in extra_failed:
            print(f"::error title=AI Monitor: {part} could not write {x}::the published file is left as it was")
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
    if a.strict and (failed or extra_failed):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
