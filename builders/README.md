# builders/ — the scheduled data builders for this repo

These are the niche lab/tools fetchers relocated from `econvitals/site` (2026-08-10,
chart-system rebuild Stage B — see `chartbook/REBUILD.md` §4), plus the ai-monitor builder
(rebuilt with its page on 2026-12-08; see its paragraph below). Each runs on a GitHub
Actions cron (`.github/workflows/<slug>.yml`), writes its output into the mirrored
`lab/<slug>/` or `tools/<slug>/` directory of THIS repo, and commits only on change.
The pages that render this data live in `econvitals/site` — no page code is here.

Retired (2026-12-01, Jason): the Housing Bubble Monitor and Built vs. Trend came off the Lab. Their
builder, workflow and last data sit in `archive/` (nothing there runs); the notes below that cite
housing-monitor describe how it worked.

| Builder | Output | Schedule | Repo secret |
|:---:|:---:|:---:|:---:|
| central-bank-stance | tools/central-bank-stance/data.json | every 3 hours (:10), plus an off-peak tick (:47) | FRED_API_KEY (fallback only: the Fed's target range is read off the Board's own page) |
| fed-dot-plot | tools/fed-dot-plot/data.json (on change) + last-run.txt (every clean run) | Wed/Thu/Sun 20:30 UTC | FRED_API_KEY (fallback only: the realized rate is read from the Board's own pages) |
| trend-gaps-industries | tools/trend-gaps/industries.json | twice a day (13:50, 18:50 UTC); rebuilds only when BLS's files are new | none (BLS's flat files are public) |
| ai-monitor | lab/ai-monitor/markets.json, jobs.json, invest.json, prod.json, use.json, booms.json, claims.json; lab/ai-monitor-future/revenue.json | daily 23:17 UTC, backstop 04:43 UTC | BEA_API_KEY |
| how-americans-are-doing | lab/how-americans-are-doing/data.json | monthly, 1st 12:00 UTC | FRED_API_KEY |
| poverty-safety-net | lab/poverty-safety-net/data.json | monthly, 3rd 08:30 UTC | CENSUS_API_KEY |

Repo secrets needed (Settings → Secrets → Actions): **FRED_API_KEY**, **CENSUS_API_KEY**, **BEA_API_KEY**.
(**EIA_API_KEY** is no longer read by anything here since 2026-12-10, when electricity left the AI Monitor; the secret can be deleted.)
This is a PUBLIC repo — keys come only from those secrets (each script also falls back to
`~/.config/macro-dashboard/.env` for local runs); never commit a key.

**ai-monitor (rebuilt 2026-12-08)** is the data behind the AI Monitor’s tabs: one file per tab or section, one
module per file in `builders/ai-monitor/parts/`, each exposing `OUT` (the file it writes) and
`build()` (returns the object; raises when it has nothing to give). `builders/ai-monitor/build_all.py`
is what the Action runs:

| Part | Writes | Reads | Needs |
|:---:|:---:|:---:|:---:|
| `markets` | `markets.json`, and `lab/ai-monitor-future/revenue.json` for the required-revenue calculator (on the Lab page “Future AI Monitor”) | SEC EDGAR company facts, Nasdaq’s historical quotes (Yahoo’s chart file only if Nasdaq fails), the Federal Reserve’s Z.1 files, BEA (API: GDP, for the stock-market-value series), Epoch AI, this repo’s `data/predictions-spotlight.json` | `requests`, `BEA_API_KEY` |
| `workers` | `jobs.json` (only its `postings` block) | Indeed Hiring Lab’s AI tracker | nothing |
| `invest` | `invest.json` | BEA’s NIPA flat file (technology investment and GDP in current dollars) | nothing |
| `prod` | `prod.json` | see the part’s docstring (productivity; “who is using AI” moved to `use` on 2026-12-10) | `requests` |
| `use` | `use.json` | Census BTOS, Ramp AI Index, Anthropic Economic Index, OpenAI Signals, Google’s ATLAS | `requests` |
| `booms` | `booms.json` | BEA’s NIPA flat file, BLS flat files, Robert Shiller’s workbook | `xlrd` |
| `claims` | `claims.json` (Jobs → Other, added 2026-12-13) | the California Policy Lab’s monthly AI-unemployment workbook | nothing |

- **Seven parts, and the Overview tab has none of its own.** Since 2026-12-10 the Overview draws the other tabs’
  own charts, so `overview.json` and `parts/overview.py` were retired (both are in git history); the
  stock-market-value series it used to build is `markets.json` → `stock_value`, and its “Who is using
  AI” section reads `use.json`. No part reads another part’s file, so the fixed order is only for a steady log.
- **A part that writes a second file names it in `EXTRA`** (`EXTRA = {"lab/…/data.json": fn}`, where
  `fn` takes the object `build()` returned and returns the second file’s object). `build_all.py` checks
  and writes it by the same rules as the main file; if it fails, the main file is still written and the
  summary says which file failed. The markets part uses this for the required-revenue calculator, a
  standalone Lab page since 2026-12-10 that reads its own file and never the Monitor’s.
- **Electricity left the page on 2026-12-10 (Jason’s ruling)**, and with it the two series the
  `invest` part used to build (the consumer price of electricity from BLS; commercial electricity
  sales from the Energy Information Administration) and the `EIA_API_KEY` secret. The part now reads
  BEA’s quarterly flat file only: investment in information processing equipment and software, its
  pieces, data-center structures and GDP, all in current dollars.
- **One part failing never stops the others.** `build_all.py` prints one line per part: `built`
  (file rewritten), `unchanged` (ran, nothing moved, file not touched), `carried forward` (ran, but
  a source failed and its last published figures stand in; the reason is written to the file’s
  `meta.warnings`, which the page shows) or `FAILED` (the part produced nothing; its published file
  is left exactly as it was). It exits 0 unless every part failed (1) or a file is not valid JSON
  (2); `--strict` also exits 1 on any single FAILED. Failures and carried-forward sources appear as
  annotations and a table on the Action run’s page. **This is a deliberate softening of the “a
  failed fetch is a failed run” rule below**: with twenty-odd sources one of them is down often
  enough that a red run would be noise, so the dated last-good store is the published file itself,
  the per-section flag is `meta.warnings`, and the alarm is the fleet host’s watch on
  `markets.json` going quiet (it moves every trading day).
- **A file is rewritten only when its content changed apart from `meta.built`**, so a weekend
  makes no commit. `markets.json` moves every trading day; the others move when
  their publisher does.
- **The Action stages only the files the parts write** (the list in the workflow’s commit step: add a
  new part’s file there as well as in `build_all.py`). `evidence.json`, `forecasts.json`, `studies.json`,
  `voices.json` and `trackers.json` are hand-checked content with no part, and `roundup.json` / `roundup/` belong to
  a separate weekly job; nothing here may write them.
- **`jobs.json` has two writers.** Its survey measures are built monthly on a Mac from Current
  Population Survey microdata (site repo, `tools/ai-monitor/pipeline/build_jobs.py`, run daily on the fleet
  host by `com.jasonfurman.ai-monitor-jobs`) and committed
  from there; the `workers` part only replaces the `postings` block and carries the rest through
  unchanged. It warns in the file when the survey part is more than about 75 days behind.
- **By hand:** `python builders/ai-monitor/build_all.py --only markets` (one part; repeatable),
  `--check` (build everything, write nothing), `--site ../site` (also copy the files into a
  site checkout’s `tools/ai-monitor/`, the copies the page falls back to; the page moved there
  on 2026-12-10, its data here stayed at `lab/ai-monitor/`). A part can also be run on
  its own (`python builders/ai-monitor/parts/markets.py`; each docstring lists its flags). Keys
  come from the environment, or on a Mac from `~/.config/macro-dashboard/.env`.
- Nothing here reads FRED or calls `api.bls.gov`. Retired on 2026-12-08 with the old page:
  `fetch_data.py`, `manual_SOURCES.md`, and `lab/ai-monitor/data.json`, `manual.json`,
  `inhouse.json` and `app.json`.

**trend-gaps-industries (2026-12-06)** is the data behind the Industries tab of Economy vs. Trend:
monthly jobs, not seasonally adjusted, in the 542 most detailed private industries of BLS's payroll
survey that do not overlap (four BLS subtotals whose pieces are also listed are dropped —
`OVERLAP_DROP` — and the build stops if any two kept industries share a NAICS code), with two
AI-exposure scores and the groups of Jason's Occasional Post on job dispersion. It
reads BLS's CES flat files (download.bls.gov, about 80 MB a release; never api.bls.gov), and BLS
republishes them with each monthly jobs report, so most runs stop at BLS's file listing
(`meta.bls_files` in the output is the stamp the published data were built from). It commits only
on change, about once a month, the day of the jobs report. Its two inputs sit beside the script:
`exposure.csv` (the scores; to rebuild them see the site repo's `tools/trend-gaps/README.md`) and
`ces-nsa-through-2026-09.csv.gz`, the post's vintage of the data, FROZEN — the builder asserts the
post's numbers on it on every run, and the site's own test (`scripts/test-trend-industries.mjs`)
holds the page's arithmetic to the same file. If BLS changes its list of detailed industries the
run fails until `exposure.csv` is rebuilt for the new list; the published file stays as it was.

**Builder inputs.** Editorial/config inputs that only the builder reads live next to the
script in `builders/<slug>/` (`housing_config.yaml`, `cb_matrix_config.yaml`). Data inputs that were seeded into this repo’s
mirrored directories are read from there, so there is exactly one copy:
`lab/how-americans-are-doing/curated.json`, and the survey part of `lab/ai-monitor/jobs.json`
(built on a Mac; see the ai-monitor paragraph above).
`lab/poverty-safety-net/geo.json` is committed and only rewritten if missing.

**Push discipline (required for any writer of this repo).** Many writers push here — these
crons, the fleet host’s refresh pipeline, auto-pushes — so a plain `git push` can be
rejected. Every workflow’s commit step is the standard pattern: stage ONLY its own output,
skip the commit when nothing changed, then a 5-attempt push loop that rebases on the
latest main (`git pull --rebase --autostash origin main`) after each rejection and fails
loudly only if all five attempts lose the race. Copy that pattern into any new workflow;
do not “simplify” it away.

**A failed fetch is a failed run (housing-monitor, 2026-09-08).** Its fetcher used to publish
the editorial placeholder from `housing_config.yaml` labeled “live via FRED” and stamped
`data_through` with TODAY’S date, then exit 0 — so a broken feed read on the page as a fresh
print and reported green. It now serves the failed row from `lab/housing-monitor/last-good.json`
(the dated value that row last returned live, committed beside `data.json`), tags every row with
`_source` (fred / fhfa / last-good / fallback / editorial) and `_date`, computes `data_through` from real
observation dates only, and exits 1. The commit step runs `if: always()` so the last-good page
still publishes while the job reports red. Any new builder that keeps serving on a fetch failure
owes the same three things: a dated last-good store, a per-row source flag, and a nonzero exit.

**No FRED series tagged “Copyrighted: Pre-approval required” (St. Louis Fed takedown request,
2026-11-02).** Check a new FRED id’s tags (`fred/series/tags`, the `cc` group) before wiring it;
a licensed series is replaced from a permitted source, not dropped. So far: the housing monitor
reads FHFA’s purchase-only house price index straight from FHFA’s keyless master file
(`https://www.fhfa.gov/hpi/download/monthly/hpi_master.csv`, public domain) in place of FRED’s
Case-Shiller, and the AI Monitor reads Indeed’s data from Indeed Hiring Lab’s own GitHub
repositories (CC BY 4.0), never from FRED’s copy (`IHLIDXUSTPSOFTDEVE`).

**Not here:** maclow (private sell-side content — its builder, Action and data stay in
`econvitals/site`), and built-vs-trend (its data was copied once and never had a writer; retired 2026-12-01, now in
`archive/lab/built-vs-trend/`). The Risk Monitor’s builder, its nightly Action and its data file left this repo on
2026-11-17: the page was rebuilt from scratch and now builds on the fleet host from
`econvitals-site/tools/risk-monitor/build.py`, which writes its data file beside the page in the site repo.
