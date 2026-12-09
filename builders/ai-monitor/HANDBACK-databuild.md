# Handback — databuild (second wave, Tuesday 2026-12-08)

The data-repo side of putting the rebuilt AI Monitor on a daily footing. Everything is on branch
`aim/databuild` of `econvitals/econvitals-data`, pushed. Nothing was merged to `main`, the Action
was never run or dispatched, and nothing in the site repo was edited except a pointer to this file.

## What was built

| File | What |
|:---:|:---:|
| `builders/ai-monitor/build_all.py` (new) | Runs the six parts in a fixed order, `overview` last. One summary line per part. `--only`, `--check`, `--strict`, `--site`. |
| `.github/workflows/ai-monitor.yml` | Python 3.12, `pip install requests xlrd`, two secrets, `build_all.py`, stages ONLY the six part files, the same rebase-and-retry push loop. Still 23:00 UTC daily. Adds `timeout-minutes: 45`. |
| `builders/README.md` | The ai-monitor entry rewritten (table row, secrets line, a new paragraph, two stale sentences). |
| `lab/ai-monitor/overview.json` | Rebuilt: 13 rows, up from 10 (see “The two real runs”). |
| `builders/ai-monitor/parts/markets.py` | Two small defect fixes — see “What I changed in a part”. |
| Removed | `builders/ai-monitor/fetch_data.py`, `manual_SOURCES.md`, `lab/ai-monitor/data.json`, `manual.json`, `inhouse.json`, `app.json`. |

## BEFORE this branch reaches `main` — four things, in this order

1. **Set two repository secrets** on `econvitals/econvitals-data` (Settings → Secrets → Actions):
   **`BEA_API_KEY`** (the `overview` part) and **`EIA_API_KEY`** (the `invest` part). Both values
   are in `~/.config/macro-dashboard/.env`. **If either is missing the run still exits 0, but it
   writes “BEA_API_KEY is not set” / “EIA_API_KEY is not set” into the public files’
   `meta.warnings`, which the page shows** (tested in a bare environment). So: secrets first.
   - `CENSUS_API_KEY` is **not needed**: no part reads it (the BTOS files are plain downloads).
     It is already a secret of the repo for another builder; the workflow does not pass it.
   - `FRED_API_KEY` is **not needed**: no part reads FRED, even as a fallback (checked by grep).
     The workflow no longer passes it. Other builders still use that secret; leave it in place.
2. **Merge the site first, or together.** The OLD page, live today, reads
   `lab/ai-monitor/data.json` from this repo. With this branch on `main` that file is gone; the old
   page would fall back to the copy in the site repo (it keeps working, frozen) and fire its
   failure beacon. Nothing on the rebuilt page reads any of the six removed files.
3. **Swap the watch row in `jobhost-ops/ops_health.py`** (below). The existing row watches
   `data.json`, which no longer exists: left alone it reports the file MISSING in the morning mail.
4. **Copy the six files into the site’s fallback folder** — the site copy of `overview.json` still
   has 10 rows; this repo’s has 13:
   `python builders/ai-monitor/build_all.py --site /path/to/site` (copies only files that differ).
   Nothing keeps those site copies current afterward; they are only what the page shows when this
   repository cannot be read.

## The watch row for `ops_health.py`

In `FRESHNESS`, **replace** the row `("AI Monitor data (GitHub Action, nightly)", HOME /
"Code/econvitals-data/lab/ai-monitor/data.json", 80, False, "", "fleet")` and its comment with:

```python
    #   ai-monitor (rebuilt 2026-12-08; cron 23:00 UTC daily): build_all.py runs six parts and
    #   COMMITS ONLY ON CHANGE, stamping no run time that counts as a change. overview.json is the
    #   one to watch because it is built last and one of its rows is the seven AI companies' share
    #   of the stock market, read from markets.json — so it moves every trading day, and it stops
    #   moving when EITHER the schedule stops OR the Markets part can no longer get prices (both
    #   price sources refusing the runner). Quiet stretches that are healthy: a weekend is Fri
    #   ~23:30 UTC -> Mon ~23:30 UTC, 72h; a Monday market holiday makes it 96h, plus cron lateness.
    #   104h clears the three-day weekend and reports a stopped schedule within about four days.
    #   If this fires on a healthy holiday week (Thanksgiving + a late cron), widen it from the
    #   repo's own commit history, as the old data.json row was.
    ("AI Monitor data (GitHub Action, nightly)",
     HOME / "Code/econvitals-data/lab/ai-monitor/overview.json", 104, False, "", "fleet"),
```

Same six-field shape as the `trend-gaps-industries` row beside it (label, path in the fleet host’s
checkout, hours, False, "", "fleet"); `code-autopull` moves the file’s time when the Action’s
commit lands. I did not edit `ops_health.py`.

**What this row does not see** (say so to Jason only if it matters): a single part that FAILS
every night while the others are fine — for example `booms` — leaves `overview.json` moving, the
run green, and that tab’s file quietly old. The run’s page shows a red annotation and the file
keeps its own dates, but nothing mails. The cheap cure, if wanted, is `--strict` in the workflow
plus `if: always()` on the commit step (any FAILED part then turns the run red while the other
five files still publish); I left it off because the brief set the exit rule.

## The two real runs (this Mac, keys from the local file, Python 3.14)

| Part | Run 1 | Run 2 | Seconds |
|:---:|:---:|:---:|:---:|
| markets | unchanged | unchanged | 24 |
| workers | unchanged | unchanged | 0.4 |
| invest | unchanged | unchanged | 1.6 |
| prod | unchanged | unchanged | 2.0 |
| booms | unchanged | unchanged | 2.6 |
| overview | **built** (104 KB) | unchanged | 2.5 |
| Total | | no file changed | 33 |

- Run 1: five parts came back identical to what the first wave committed a few hours earlier (so
  “unchanged”, not “built” — they did fetch everything again). `overview` was rebuilt because it
  could now read the other parts’ files: it gained **the seven companies’ share of the stock
  market (21.91% on 2026-12-08), the recent-graduate unemployment gap (1.02, October 2026) and the
  share of exposed occupations losing jobs (48.2%, October 2026)**. No warnings.
- Run 2: nothing changed, `git status` clean apart from run 1’s file. Exit 0 both times.
- Files: 612 KB for the six together; the largest is `jobs.json` at 248 KB.

Other things exercised, in a scratch copy with no keys, no `xlrd` and an empty home folder:
`invest`, `booms` and `overview` each reported “carried forward” with the reason, the other parts
were untouched, exit 0; a second such run rewrote nothing; a missing `jobs.json` gave `workers
FAILED` with the others still running (exit 0; exit 1 with `--strict`; exit 1 when it was the only
part); a corrupt `jobs.json` gave exit 2; `--check` left a deliberately altered file byte-identical.

## What I changed in a part (`parts/markets.py` only — both in the price fallback)

1. **`yahoo_closes`: the request no longer sends the long browser User-Agent.** With Nasdaq forced
   to fail, the second source answered **HTTP 429 every time, from this Mac** — so the fallback had
   never worked and the `seven` section was simply carried forward. Yahoo accepts the plain
   Econvitals User-Agent that `http_get` sends by default. After the change, with Nasdaq forced to
   fail, all eight tickers came from the second source and **every number in the share series
   matched the Nasdaq build exactly** (1,009 days, largest difference 0).
2. **`closes`: after Nasdaq fails once in a run, it is not asked again in that run.** Nasdaq’s
   service is known to hang, not refuse, on some data-center addresses; three 60-second tries for
   each of eight tickers is about 25 minutes, past the 15-minute limit `build_all.py` gives a part
   — the Markets part would have FAILED outright instead of falling back. Now the cost is about
   three minutes, once.

Nothing else in `parts/` was edited.

## Cloud risks (none could be tested from here — the Action was never run)

- **Nasdaq refusing or hanging on a GitHub runner** — likely. Then the second source is used and
  `markets.json` carries eight warnings (“prices for NVDA: Nasdaq failed …; the second source was
  used”) **every day, and the Markets tab shows them to readers.** The numbers are the same. If
  the first cloud run shows this, the Markets owner should make that warning internal (printed,
  not published) — one line in `closes`.
- **Both price sources refusing** — the second one rate-limits by address too. Then `seven` is
  carried forward, `overview.json` stops moving, and the watch row fires in about four days.
- **Ramp’s page** (`prod`) is a web app read with a browser User-Agent: the likeliest source to
  refuse a runner. It carries forward and says so.
- **SEC EDGAR** (seven company-facts files, about 5 MB each, with a contact User-Agent and a pause)
  and **BLS flat files** should be fine: the Economy vs. Trend industries Action already reads
  `download.bls.gov` from a runner with the same User-Agent, green every day.
- **Census, the Federal Reserve, BEA’s flat file, Shiller’s site, Hugging Face, OpenAI, Epoch,
  Indeed** — plain downloads, untested from a runner; each carries forward on failure.
- **Time.** 33 seconds here. Downloads are about 100 MB a run (BEA’s flat file 36 MB, BLS 17 +
  4 MB, SEC about 35 MB, the Federal Reserve 8 MB, the rest small). On the day Anthropic
  publishes a new release `prod` also streams one file of about 220 MB (first wave: a minute or
  two). Expect one to three minutes on a runner; the job limit is 45 minutes and a single part is
  stopped at 15 and reported FAILED.
- **Repository growth.** `markets.json` (124 KB) and `overview.json` (104 KB) are one-line files
  that change every trading day, so each day’s commit stores both again: roughly 20 MB a year of
  history. Fine for now; worth knowing.
- **`jobs.json` has two writers.** If the monthly Mac step pushes a new survey layer during the
  minute the Action is running, the Action’s rebase will conflict on that one-line file and the
  run fails red (nothing lost; the next night is clean). Avoid pushing the survey layer between
  23:00 and 23:30 UTC.
- **A source outage no longer makes a commit a day.** `booms` quotes the stamp of the file it
  carried from in its warning; `build_all.py` ignores stamps inside warnings when deciding whether
  a file changed.
- **Python.** Run here on 3.14; the Action uses 3.12. Every part and `build_all.py` parse as 3.12
  (checked with the 3.12 grammar), but nothing was executed on 3.12 — there is none on this Mac.
- **Not in this repo at all:** `voices.json` and `trackers.json` exist only in the site folder.
  The Research tab will get them from the site’s own copy (the fallback) on every visit, which
  fires the page’s failure beacon. The lead should copy both into `lab/ai-monitor/` here.

## What was retired, and what reads what

Searched both working copies for every name before removing:

| Removed | Who read it |
|:---:|:---:|
| `builders/ai-monitor/fetch_data.py` | only the old workflow |
| `builders/ai-monitor/manual_SOURCES.md` | only docs of the old builder |
| `lab/ai-monitor/data.json` | the OLD page’s `app.js` (on site `main` today — see “BEFORE”, item 2) and the `ops_health.py` row |
| `lab/ai-monitor/manual.json`, `inhouse.json` | only `fetch_data.py` |
| `lab/ai-monitor/app.json` | nothing in this repo; the site’s registry tests read the SITE’s own copy |

Kept: nothing of the old builder. Still mentioning the old files in the **site** repo (not mine to
edit): `lab/ai-monitor/README.md` (“Files” and “Updating” still describe `fetch_data.py`,
`manual.json`, `inhouse.json`); the site’s own `data.json`, `manual.json`, `inhouse.json` and
`pipeline/build_inhouse.py`; and `scripts/data-bundle.manifest.json`, which lists the four removed
files and is regenerated by the chartbook’s publish step on its own.

## How to run it by hand

```sh
cd ~/Code/econvitals-data            # or any checkout
set -a; . ~/.config/macro-dashboard/.env; set +a       # optional: the parts read that file themselves
~/.venvs/chartbook/bin/python builders/ai-monitor/build_all.py --only markets     # one part
~/.venvs/chartbook/bin/python builders/ai-monitor/build_all.py --check            # all, write nothing
~/.venvs/chartbook/bin/python builders/ai-monitor/build_all.py                    # the daily run
```

`--only` repeats (`--only markets --only overview`). A part can also be run directly
(`python builders/ai-monitor/parts/markets.py`); each docstring lists its own flags, and note that
some parts’ own commands exit 1 after writing when a source was carried forward — `build_all.py`
does not.

## Not done

- The Action has not run in the cloud; every cloud item above is a forecast, not a finding.
- No watch on the monthly survey step itself beyond the warning the `workers` part writes into
  `jobs.json` when the survey is about 75 days behind (a warning in a file, not a mail).

## Three things to try first to break it

1. Unset both secrets on a fork and run: the run is green and the files carry “… is not set”.
2. Block `api.nasdaq.com` and run `--only markets`: about three minutes, then the second source.
3. Put `NaN` into any part’s output: the file must not be replaced and the part must say FAILED.
