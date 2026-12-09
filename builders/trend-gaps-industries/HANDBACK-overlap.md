# Handback — helper `overlap` (Wednesday 2026-12-09, afternoon Eastern)

**The job:** the Industries view double-counted some jobs. Four of the 546 “leaf” series were BLS
subtotals whose pieces are also on the list. All four are now dropped, the groups are recomputed on the
542 that remain, and the build stops if a fifth overlap ever appears. **Everything in the work order and
its three additions is done.** Nothing is merged: three branches are pushed and wait for the lead.

| branch | repository | what the lead does with it |
|:---:|:---:|:---:|
| `aim2/overlap` | econvitals/econvitals-data | to `main` (both pages read it) |
| `aim2/tg` | econvitals/site | onto `trend-gaps-industries` (the preview, draft PR #16) |
| `aim2/overlap` | econvitals/site | the shared files to `main` (the AI Monitor) |

## The page’s numbers against the work order

From the page’s own engine (`industries-engine.js`) on the rebuilt data file, and read again off the
rendered page on both sites. October 2026 data: August–October 2026, trend March 2015–February 2020,
relative to total private, 3-month average, groups weighted in logarithms by 12-month average jobs.

| Group | Now: page | Now: expected | November 2022: page | November 2022: expected |
|:---:|:---:|:---:|:---:|:---:|
| Heavily AI exposed (55) | −4.1 | −4.1 | +4.1 | +4.1 |
| Extremely exposed (top 5) | −11.0 | −11.0 | +6.3 | +6.3 |
| Felten (57) | −2.1 | −2.1 | +2.9 | +2.9 |
| Goldman’s 14 | −7.7 | −7.7 | +6.2 | +6.2 |
| Computer and software (9) | −9.8 | −9.8 | +7.9 | +7.9 |
| All other 46 | −1.8 | −1.8 | +2.7 | +2.7 |

| Booms and busts at ±25 percent | Page | Expected |
|:---:|:---:|:---:|
| October 2026, all 542 | 34 and 24 | 34 and 24 |
| October 2026, heavily AI exposed | 6 and 4 | 6 and 4 |
| 2001-peak trend, November 2007 (80 months after), all | 70 and 73 | 70 and 73 |
| 2001-peak trend, November 2007, heavily AI exposed | 3 and 22 | 3 and 22 |
| 2007-peak trend, August 2014 (80 months after), all | 59 and 58 | 59 and 58 |
| 2007-peak trend, August 2014, heavily AI exposed | 9 and 4 | 9 and 4 |
| Rolling trend (five years ending 81 months before), October 2026 | 34 and 24 | 34 and 24 |

Other figures the work order states, all matched: 542 industries; 98.03 percent of private jobs on
12-month average jobs to October 2026 (`meta.share_private` 0.9803); group sizes 55 / 5 / 57 / 14 / 9 /
46 / 57 (least exposed); into the heavily exposed group comes Monetary authorities-central bank, out goes
`60561490`. (The work order calls the newcomer `52100000`; its CES series code is `55521000`, NAICS 521 —
the same industry.) The 542 series that remain carry exactly the values they had before; only the four
are gone.

## What changed

### 1. `econvitals-data`, branch `aim2/overlap`

- `builders/trend-gaps-industries/build.py`
  - `OVERLAP_DROP`: the four codes, each with its BLS label, name and reason, as an explicit commented list
    (the post’s replication code does the same).
  - `overlaps()`: the general rule. It reads every NAICS code in every kept label (not only the first) and
    reports any two industries that share a code or where one refines the other. The build **stops** if any
    two kept industries overlap, if a listed series is gone or has a different label, or if a listed series
    no longer overlaps anything. Tested: taking any one of the four off the list stops the build and names
    the pair; on today’s BLS list the rule flags exactly those four and nothing else.
  - `make_groups`: Felten is 57 and its description takes the count from the data; sizes asserted
    (`fel10` 57, the rest unchanged).
  - `POST` (the September numbers asserted on every run) recomputed on the 542: heavily AI exposed −3.9
    (November 2022: +4.1); extremely −10.6 (+6.3); Felten −1.8 (+2.9), 57; Goldman’s 14 −7.7 (+6.1);
    computer and software −9.4 (+7.9); all other 46 −1.7 (+2.7); 33 booms and 24 busts of 542; rolling 33
    and 22.
  - `meta` of the output now carries `n` (542), `share_private` (0.9803) and `dropped` (the four, with
    names), so a page can state them from the file.
- `exposure.csv`: the four rows removed (542 rows; every other byte as before).
- `tools/trend-gaps/industries.json`: rebuilt with the builder from BLS’s bulk files (download.bls.gov,
  stamp 2026-12-04 08:30 Eastern; `api.bls.gov` never called). Through October 2026.
- `ces-nsa-through-2026-09.csv.gz`: **not rewritten** — see “Decisions” below.
- Comment lines in `.github/workflows/trend-gaps-industries.yml` and `builders/README.md` (546 → 542).

### 2. `econvitals/site`, branch `aim2/tg` (from `trend-gaps-industries`)

Shared with main, byte-identical there:
- `tools/trend-gaps/industries.json` — the fallback, a copy of the rebuilt data file.
- `tools/trend-gaps/industries.js`, `industries.css` — comments only: no typed count left. Every count a
  reader sees in the view already came from the data file (checked on the rendered page: “546” appears
  nowhere in the view).
- `tools/trend-gaps/industries.lock.json` — rewritten with `--write-lock`.
- `scripts/test-trend-industries.mjs` — the September numbers move with the data file; new checks: the
  dropped series are listed in the data and none is on the page; no two industries on the page overlap;
  the frozen file holds the page’s industries and the four, nothing else; and Economy vs. Trend’s own page,
  where it types a count of industries or a share of private jobs, types the data file’s (this caught the
  stale “546” and “99 percent” before the About text was changed).
- `scripts/test-industries-one-copy.mjs` — one comment line.

This branch only:
- `tools/trend-gaps/index.html` — 542 and 98 percent; one sentence in About naming the four dropped
  series and why; Felten 57; “about 200 different Felten scores” (203 on the 542).
- `tools/trend-gaps/README.md` — a “No job counts twice” paragraph, the new September and October numbers.
- `tools/trend-gaps/app.js` (two comments), `shot_industries.py` (reads the count and the gap from the data
  instead of typing them), `NEXT.md` (the replication bullet now says the script must apply the same list).

### 3. `econvitals/site`, branch `aim2/overlap` (from `main`)

Only the shared files listed above (six files). **Nothing under `lab/ai-monitor/` was touched.**

## The shared files are identical on the two lines

SHA-256 of each file as committed on `aim2/tg` and on site `aim2/overlap` — the same on both:

| file | SHA-256 |
|:---:|:---:|
| `tools/trend-gaps/industries.js` | `837cf2a3522a11a289c9dc76894f442f91d04de22ce342a406e8eafd54d1cc38` |
| `tools/trend-gaps/industries-engine.js` (unchanged) | `845f561db09a6e6324a2f2bade6bf2738a8257e7281f70fb0245a2f376b22502` |
| `tools/trend-gaps/industries-keys.js` (unchanged) | `40c4517ea2dc3f9dffc8a2f01d5aacc4e6a2bb068691cb933c6ea2ef45ccbebe` |
| `tools/trend-gaps/industries.css` | `947a1632f11048aaa30f12f38566a6339a5e3dcbb8bb4816a6b159367ef10332` |
| `tools/trend-gaps/industries.lock.json` | `7cd64bb0c0727ff6ee48108f4b1698bca86247856241db2b00dce442b0b337d3` |
| `tools/trend-gaps/industries.json` (also the data repository’s file) | `7e3bfd521f5dafe49248830e41c872da5408b5bef2d38712cab72059c404bf4e` |
| `tools/trend-gaps/build/ces-nsa-through-2026-09.csv.gz` (unchanged; also the data repository’s) | `19be5f25d4fc2522d6c33d850af574f23b70299c19b2b8a9b6b33037baf04583` |
| `scripts/test-trend-industries.mjs` | `2d027bffdda832c2dbec84aa5a2d88714dbf028b2841749c5abeb2ce4a5bcd49` |
| `scripts/test-industries-one-copy.mjs` | `c2e32f7a93db0f2a14a65e24989d3437f5738c16dbe8bd0ff4d972409e87927d` |

The lock’s four entries equal the first four hashes above.

## Every check in `netlify.toml`’s build command, on both site copies

| check | `aim2/tg` | site `aim2/overlap` |
|:---:|:---:|:---:|
| `bash scripts/deliverable-check.sh` | pass | pass |
| `node scripts/lint-macro-layout.mjs` | pass | pass |
| `node scripts/test-gate.mjs` | pass | pass |
| `node scripts/test-chart-refs.mjs` | pass | pass |
| `node scripts/test-house-colors.mjs` | pass | pass |
| `node scripts/test-chart-downloads.mjs` | pass | pass |
| `node scripts/test-fiscal-explorer.mjs` | pass | pass |
| `node scripts/test-alt-text.mjs` | pass | pass |
| `node scripts/test-trend-industries.mjs` | pass | pass |
| `node scripts/test-industries-one-copy.mjs` (in main’s build command only) | **fails here, as expected — see below** | **fails here, as expected — see below** |
| assemble (`rsync` to `_dist`, `build-sitemap.mjs`, `build-feeds.mjs`) | pass | pass |

**The one-copy test, honestly.** Run in these working copies it fails two of its checks: “the shared
files are byte-identical to `origin/trend-gaps-industries`’s” and “… to `origin/main`’s”. That is the test
doing its job: `industries.js` and `industries.css` changed (comments), and the two real branches still
hold the old ones until the lead moves them. Its other checks (the lock, no copy under `lab/ai-monitor/`,
the Monitor mounts the shared view) pass. **Proof it passes once both are moved:** in a scratch
repository where `trend-gaps-industries` = `aim2/tg` and `main` = site `aim2/overlap`, the test ends “OK:
one copy of the Industries view” on both. On Netlify the cross-branch half is skipped (shallow checkout),
so neither deploy is blocked; but **move the two site branches together**, since between the two moves a
full local checkout of either would fail this test.

## Looking at the pages (served locally, the data address answered with the rebuilt file)

- `/tools/trend-gaps/?p=industries` from `aim2/tg` at 1,280 and 390 px: answer box “34 of 542 industries
  are at least 25% above trend and 24 are at least 25% below. Heavily AI exposed industries are 4.1% below
  trend; in the three months to November 2022 they were 4.1% above trend”; the six tiles as in the table
  above; “All 542 industries”, “Heavily AI exposed (55)”, Felten (57); the 2001 and 2007 trends open on
  70 and 73, and 59 and 58; no sideways overflow, no straight quotes, no page errors. The tool’s own
  click-through (`shot_industries.py`) ends `errors: none` at both widths.
- `/lab/ai-monitor/?p=jobs&jobs_v=industries` from site `aim2/overlap`, Lab gate opened as `shot.py` does:
  the same words and numbers at both widths; `lab/ai-monitor/shot.py --tabs jobs` ends `errors: none`.

## Decisions taken (nobody to ask)

- **The frozen September file is left byte for byte as it was**, in all three places. It still has the
  four series as columns; the builder and the test read only the 542 and both fail if the file ever holds
  anything other than the 542 plus those four. This keeps “frozen” literally true and removes any chance of
  the three copies differing. The expected September numbers moved, as the work order said they would.
- **`exposure.csv` lost its four rows** rather than keeping them and filtering, so the top-10-percent
  cutoffs are taken on the 542, as in the post.
- **The page’s About text on Economy vs. Trend still types “542” and “98 percent”** (it is static text),
  but the build’s test now fails if either differs from the data file, so it cannot go stale silently.

## For the lead

- **Order of the moves.** The data can go first: the view takes every count from the data file, so both
  live pages show 542 at once. Until the site branches follow, Economy vs. Trend’s About text on the
  preview still says 546 and 99 percent.
- **The AI Monitor’s own text still says 546** on main — `lab/ai-monitor/tab-jobs.js` line 267 (“Jobs in
  546 detailed industries against their own trends”) and `tab-about.js` lines 70–77 (546, and the Felten
  58), plus its docs. Not touched, as instructed; `meta.n`, `meta.share_private` and `meta.dropped` are in
  the data file for whoever updates them.
- **The data repository’s Action** keeps running the old builder on `main` until the merge; BLS’s files are
  unchanged, so it does nothing in the meantime. After the merge its next run should print “BLS’s files
  are unchanged”.

## Could not do

- Nothing in the brief was left undone. Not done because the brief forbids it: no merge to `main` or
  `trend-gaps-industries`, no pull request, no deploy, and the live preview at
  `deploy-preview-16--econvitals.netlify.app` was not looked at (it still serves the old branch).
- Not compared line by line with `~/work-scratch/aitrend_oct/code/gaps.py`: the check was against the
  work order’s table, which every number matches, and the drop list is the same four codes as its
  `OVERLAP_DROP`.
