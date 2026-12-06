# builders/ — the scheduled data builders for this repo

These are the niche lab/tools fetchers relocated from `econvitals/site` (2026-08-10,
chart-system rebuild Stage B — see `chartbook/REBUILD.md` §4), plus one new one
(ai-monitor, which previously had no scheduled refresh anywhere). Each runs on a GitHub
Actions cron (`.github/workflows/<slug>.yml`), writes its output into the mirrored
`lab/<slug>/` or `tools/<slug>/` directory of THIS repo, and commits only on change.
The pages that render this data live in `econvitals/site` — no page code is here.

Retired (2026-12-01, Jason): the Housing Bubble Monitor and Built vs. Trend came off the Lab. Their
builder, workflow and last data sit in `archive/` (nothing there runs); the notes below that cite
housing-monitor describe how it worked.

| Builder | Output | Schedule | Repo secret |
|:---:|:---:|:---:|:---:|
| central-bank-stance | tools/central-bank-stance/data.json | every 3 hours (:10) | FRED_API_KEY (fallback only: the Fed's target range is read off the Board's own page) |
| fed-dot-plot | tools/fed-dot-plot/data.json | Wed/Thu/Sun 20:30 UTC | FRED_API_KEY (fallback only: the realized rate is read from the Board's own pages) |
| trend-gaps-industries | tools/trend-gaps/industries.json | twice a day (13:50, 18:50 UTC); rebuilds only when BLS's files are new | none (BLS's flat files are public) |
| ai-monitor | lab/ai-monitor/data.json | daily 23:00 UTC | FRED_API_KEY |
| how-americans-are-doing | lab/how-americans-are-doing/data.json | monthly, 1st 12:00 UTC | FRED_API_KEY |
| poverty-safety-net | lab/poverty-safety-net/data.json | monthly, 3rd 08:30 UTC | CENSUS_API_KEY |

Repo secrets needed (Settings → Secrets → Actions): **FRED_API_KEY**, **CENSUS_API_KEY**.
This is a PUBLIC repo — keys come only from those secrets (each script also falls back to
`~/.config/macro-dashboard/.env` for local runs); never commit a key.

**trend-gaps-industries (2026-12-06)** is the data behind the Industries tab of Economy vs. Trend:
monthly jobs, not seasonally adjusted, in the 546 most detailed private industries of BLS's payroll
survey, with two AI-exposure scores and the groups of Jason's Occasional Post on job dispersion. It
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
`lab/ai-monitor/manual.json` + `inhouse.json` (update recipe:
`builders/ai-monitor/manual_SOURCES.md`) and `lab/how-americans-are-doing/curated.json`.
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
Case-Shiller, and the AI monitor reads Indeed’s software-development postings index from Indeed
Hiring Lab’s own GitHub release (`hiring-lab/job_postings_tracker`, CC BY 4.0) in place of FRED’s
`IHLIDXUSTPSOFTDEVE` — the same index to two decimals.

**Not here:** maclow (private sell-side content — its builder, Action and data stay in
`econvitals/site`), and built-vs-trend (its data was copied once and never had a writer; retired 2026-12-01, now in
`archive/lab/built-vs-trend/`). The Risk Monitor’s builder, its nightly Action and its data file left this repo on
2026-11-17: the page was rebuilt from scratch and now builds on the fleet host from
`econvitals-site/tools/risk-monitor/build.py`, which writes its data file beside the page in the site repo.
