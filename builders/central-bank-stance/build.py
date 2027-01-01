#!/usr/bin/env python3
"""
Global Central Bank Stance Matrix — data builder (BIS spine + same-day feeds).

Pulls daily policy-rate history for 12 major central banks from the BIS
"Central bank policy rates" dataset (WS_CBPOL) and writes a single self-contained
`data.json` into tools/central-bank-stance/, which the Lab page reads.

BIS publishes in batches and can trail by a week — and can stop: it has not relayed the
Reserve Bank of India since 2026-07-23. So for five banks — the ECB, Bank of England and
Bank of Canada from their machine-readable feeds, the Fed and the RBI from their own web pages —
`fast_sources.py` tops the history up to the current day before anything is derived (see
`apply_fast`). Every row carries the date it is current through and the source that served
it. The order for any bank is: its own fast source, then BIS, then (only if the config
carries one) a hand entry.

For each bank we derive, straight from the rate history:
  - current rate (the Fed is shown as its 25bp target range around the BIS midpoint)
  - the last move (date, size in bp, direction)
  - the cycle phase (Hiking / On Hold / Cutting / Paused) from the size and
    recency of that last move, with a config override available
  - year-to-date change in bp
  - a compact step-path sparkline (change-points only)

"Next expected move" is a desk view set in cb_matrix_config.yaml; when unset the
page shows an automatic qualitative lean from the phase. BIS has no forward path.

A bank BIS has stopped relaying and no source can serve can carry a `manual_rate` in the
config — the value, its decision date and the source, entered by hand from the central
bank's own release (see `apply_manual`). It is spliced on like a fast feed, only while it
is newer than everything else, and the row says it was entered by hand. It is the
emergency fallback, not a routine: India carried one for a day (2026-10-21) between the
BIS relay stopping and the RBI fast source going in; `--check-stale` fails the run if one
is left unverified for more than STALE_AFTER_DAYS.

Refreshes every 3 hours via .github/workflows/central-bank-stance.yml. BIS and every fast
feed are keyless: the US target range is read off the Board's own page (openmarket.htm),
and FRED_API_KEY (a secret on this repo) is used only when that page fails, for FRED's
DFEDTARU/DFEDTARL. With neither, the US row simply falls back to BIS.
Run by hand any time with:  python3 build.py

This is an experimental Lab monitor: the phase classification is a transparent
heuristic, not an official central-bank characterization.
"""

from __future__ import annotations

import csv
import functools
import io
import json
import sys
import urllib.request
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover
    sys.exit("PyYAML is required: pip install pyyaml")

import fast_sources
import markets as markets_mod
import diffusion as diffusion_mod
import feeds as feeds_mod

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent  # builders/central-bank-stance/ -> repo root
CONFIG = HERE / "cb_matrix_config.yaml"
MEETINGS = HERE / "meetings.yaml"
OUT = REPO / "tools" / "central-bank-stance" / "data.json"
#: THE one table of policy rates (2026-12-24): country -> the rate in force, the day it was last read, the
#: last move, a decided move not yet in force. The home page's and the International page's tables
#: read it (chartbook build_dashboard `_policy_rate`, econvitals-site applyPolicyRates), so no page
#: looks a rate up for itself. Written from the same rows as OUT, in the same run.
RATES = REPO / "data" / "policy_rates.json"
#: Countries in that table beyond the page's twelve banks: (BIS area, country, bank).
TABLE_ONLY = [("BR", "Brazil", "Central Bank of Brazil")]
# The full text of each bank's latest decision statement, for the fleet host's desk job to
# summarize (macro-briefing cb_desk.py); the page never reads it.
STATEMENTS = REPO / "tools" / "central-bank-stance" / "statements.json"

BIS_URL = (
    "https://stats.bis.org/api/v2/data/dataflow/BIS/WS_CBPOL/1.0/"
    "D.{area}?startPeriod=2015-01-01&format=csv"
)
BIS_BULK_URL = "https://data.bis.org/static/bulk/WS_CBPOL_csv_flat.zip"   # same dataset, another server
SOURCE_URL = "https://data.bis.org/topics/CBPOL"
HIST_YEARS_ON_PAGE = 3  # how much of the step path to ship for the sparkline
BASIS_TOL = 0.011       # max |fast - BIS| on BIS's own last date before we refuse to splice
# A hand entry (manual_rate) must not go stale silently. The RBI's MPC meets about every two
# months, so a `verified` date more than this many days old means nobody re-read the bank's
# page after a decision. `--check-stale` exits 1 on it; the workflow runs that AFTER the
# publish, so the matrix still ships and GitHub's failure email is the alarm.
STALE_AFTER_DAYS = 75
# A bank with its own fast source that ends up served by BIS is only fine while BIS is
# current. Past this many days the feed has failed AND BIS is stale (India's relay stopped
# at 2026-07-23), so `--check-stale` fails the run on it too — same alarm, same channel.
FEED_FALLBACK_AFTER_DAYS = 45
# Hand-written text in the config — a desk view (`next_move`) and a phase override
# (`phase_override`) — is a dated opinion. It expires when the bank has made a policy
# decision since it was written, after this many days, or when it is undated. An expired
# desk view is published as "Review pending" (never as stale text) and an expired override
# is dropped so the rule speaks; the build WARNs and `meta.review_pending` names the banks
# for the daily ops mail. Not a `--check-stale` failure: the page is already honest about
# it, and a failing Action every three hours until someone rewrites two sentences is noise.
DESK_VIEW_MAX_AGE_DAYS = 60
# meetings.yaml is hand-maintained once a year from each bank's own schedule page. When a
# bank's last listed decision date is within this many days of today (and the bank has no
# rule, like the PBoC's 20th-of-the-month fixing), the bank is listed in meta.calendar_running_out
# and the daily 6:10 ops mail names it (jobhost-ops ops_health) — not an Action failure, because a
# bank whose site refuses automation (the RBNZ, 2026-10-25) would otherwise fail every run.
CALENDAR_RUNWAY_DAYS = 60


# ----------------------------------------------------------------------------- fetch
@functools.lru_cache(maxsize=1)
def bulk_rates() -> dict[str, list[tuple[str, float]]]:
    """Every daily series from 2015 in the BIS's own bulk file (a 4 MB zip on its separate file
    server), by REF_AREA. Headings and coded values there read "CODE:Label"."""
    req = urllib.request.Request(BIS_BULK_URL, headers={"User-Agent": "jfmacro-lab/1.0"})
    body = urllib.request.urlopen(req, timeout=120).read()
    out: dict[str, list[tuple[str, float]]] = {}
    with zipfile.ZipFile(io.BytesIO(body)) as z, z.open(z.namelist()[0]) as f:
        rows = csv.reader(io.TextIOWrapper(f, encoding="utf-8", newline=""))
        head = [h.split(":")[0] for h in next(rows)]
        fq, ar, tp, ov = (head.index(k) for k in ("FREQ", "REF_AREA", "TIME_PERIOD", "OBS_VALUE"))
        for row in rows:
            if row[fq].split(":")[0] != "D" or row[tp] < "2015" or row[ov] in ("", "NaN"):
                continue
            try:
                out.setdefault(row[ar].split(":")[0], []).append((row[tp], float(row[ov])))
            except ValueError:
                continue
    for s in out.values():
        s.sort(key=lambda t: t[0])
    return out


def fetch_series(area: str) -> list[tuple[str, float]]:
    """Daily BIS policy rate for one REF_AREA -> chronological [(iso_date, value)]. When the data
    service does not answer (503 from 2026-12-23 for two days and more), the same series is read
    from the bulk file; if that fails too, the service's own error is raised."""
    url = BIS_URL.format(area=area)
    req = urllib.request.Request(url, headers={"User-Agent": "jfmacro-lab/1.0"})
    try:
        raw = urllib.request.urlopen(req, timeout=60).read().decode("utf-8")
    except Exception as e:  # noqa: BLE001
        try:
            series = bulk_rates().get(area)
        except Exception as e2:  # noqa: BLE001
            print(f"[{area}] BIS bulk file failed too ({e2!r})", file=sys.stderr)
            series = None
        if not series:
            raise
        print(f"[{area}] BIS data service failed ({e!r}); read from its bulk file, through "
              f"{series[-1][0]}", file=sys.stderr)
        return list(series)
    out: list[tuple[str, float]] = []
    for row in csv.DictReader(io.StringIO(raw)):
        d, v = row.get("TIME_PERIOD"), row.get("OBS_VALUE")
        if not d or v in (None, "", "NaN"):
            continue
        try:
            out.append((d, float(v)))
        except ValueError:
            continue
    out.sort(key=lambda t: t[0])
    return out


# ------------------------------------------------------------------------ fast lane
def apply_fast(code: str, series: list[tuple[str, float]]):
    """Splice a same-day feed onto the end of the BIS history for one bank.

    BIS trails by up to a week, so for the four majors with their own machine-readable
    policy rate we append the observations BIS has not caught up to yet. Everything
    downstream (last move, phase, YTD, sparkline) then recomputes untouched.

    The basis is CHECKED, never assumed: the feed must agree with BIS on BIS's own
    last date. A feed that is late, broken or reporting a different concept is dropped
    and the row silently falls back to BIS — today's behavior, not a blank row.
    """
    entry = fast_sources.FAST.get(code) or fast_sources.TABLE_ONLY.get(code)
    if not entry:
        return series, None
    label, fn = entry
    # The feed must cover BIS's own last date to be checked against it, so when BIS has
    # stopped (India: 2026-07-23) the window is widened back to that date.
    start = min(fast_sources.lookback_start(), series[-1][0])
    try:
        fast = fn(start)
    except Exception as e:  # noqa: BLE001
        print(f"[{code}] fast source unavailable ({e!r}); BIS only", file=sys.stderr)
        return series, None
    if not fast:
        return series, None
    # A feed with a fallback of its own (the Fed: the Board's page, FRED only if it fails)
    # names the one that answered, so the row never credits a source that did not serve it.
    label = getattr(fn, "served_by", None) or label

    bis_date, bis_value = series[-1]
    ref = value_on_or_before(fast, bis_date)
    if ref is None or abs(ref - bis_value) > BASIS_TOL:
        print(f"[{code}] fast source disagrees with BIS on {bis_date} "
              f"({ref} vs {bis_value}); not splicing", file=sys.stderr)
        return series, None

    newer = [(d, v) for d, v in fast if d > bis_date]
    if not newer:
        return series, {"label": label, "through": bis_date, "gained_days": 0}
    gained = (datetime.strptime(newer[-1][0], "%Y-%m-%d").date()
              - datetime.strptime(bis_date, "%Y-%m-%d").date()).days
    return series + newer, {"label": label, "through": newer[-1][0], "gained_days": gained}


def prior_series(row: dict | None) -> list[tuple[str, float]]:
    """The rate history the last build published for a bank (its `path`: every change since 2023 and
    the latest reading), as a series the build can start from, or [].

    BIS answering nothing used to freeze the whole row: on 2026-12-23 its API went to 503 for more
    than a day, and with it stopped the market odds, the desk text, the meeting count-down and the
    page's "Data through" date, none of which come from BIS."""
    pts = [(p["date"], float(p["value"])) for p in (row or {}).get("path") or []]
    if pts and row.get("rate") is not None and str(row.get("as_of") or "") >= pts[-1][0]:
        # `path` rounds nothing the page shows, but the row's own date and rate are the record
        pts = [p for p in pts if p[0] != row["as_of"]] + [(row["as_of"], float(row["rate"]))]
    return pts


def prior_fast_row(code: str, fast, series: list[tuple[str, float]], prior: dict):
    """The prior run's row for a bank whose own feed served it last time but did not answer
    this run, when that row is newer than anything BIS holds — else None.

    Without this a feed hiccup hands the row back to an older BIS reading: on 2026-12-08 the
    RBI's page answered HTTP 418 at the 00:04Z run and India went back to 5.50 (BIS, Oct 19)
    four days after the 6.00 hike, and the home page was built from that copy. The failure
    is still named in meta.feed_errors, so a feed that stays down is reported as before."""
    if fast is not None or code not in fast_sources.FAST:
        return None
    p = prior.get(code) or {}
    if p.get("fast") and p.get("rate") is not None and str(p.get("as_of") or "") > series[-1][0]:
        return p
    return None


# ---------------------------------------------------------------------- hand entry
#: Banks whose own decision headline names the new rate in a fixed form ("Bank of Canada raises
#: the policy rate by 25 basis points to 2¾%"). Their fast feed lags the decision by a day or more
#: (Valet V39079 printed 2.50 for the day of the 2026-12-09 hike and nothing after it for two
#: days), so the rate cell read "2.50% through Dec 9" beside the bank's own "raised … to 2.75%".
#: The RBNZ ("OCR increased by 25 basis points to 3%") and the Riksbank ("Policy rate raised to
#: 2 per cent") read through BIS, which ran five days behind the RBNZ's 2026-12-09 hike.
#: The Bank of Japan's change release is titled only "Change in the Guideline for Money Market
#: Operations"; the rate is in its body, which the feed's excerpt carries ("The Bank will encourage
#: the uncollateralized overnight call rate to remain at around 1.5 percent"). BIS read 1.25
#: through Dec 15 beside the bank's own 2026-12-18 move to 1.5 (econvitals patrol, 2026-12-21).
#: Since 2026-12-24 every bank whose rate feed can trail its decision is here, not only the ones
#: caught doing it: the Bank of England and Norges Bank name the rate in the headline, the RBA, the
#: SNB and the PBoC in the statement's opening. (The Fed, the ECB and the RBI are read the same day
#: from their own rate pages.)
DECISION_TOPUP = {"CA", "NZ", "SE", "JP", "GB", "NO", "AU", "CH", "CN"}
DECISION_FROM_EXCERPT = {"JP", "AU", "CH", "CN"}
_GUIDELINE_RATE = __import__("re").compile(
    r"uncollateralized\s+overnight\s+call\s+rate\s+to\s+remain\s+at\s+around\s+(-?\d+(?:\.\d+)?)\s*percent",
    __import__("re").I)
_FRAC = {"¼": 0.25, "½": 0.5, "¾": 0.75}
_DECISION_RATE = __import__("re").compile(
    r"\b(raise[sd]|increase[sd]|lower(?:s|ed)|cuts?|reduce[sd])\b.*?\bto\s+(\d+)?([¼½¾]|\.\d+)?\s*(?:per\s*cent|%)",
    __import__("re").I)


def decision_rate(title: str):
    """The new rate a change headline names, or None (a hold, or a headline not in the form)."""
    m = _DECISION_RATE.search(title or "")
    if not m or (m.group(2) is None and not m.group(3)):
        return None
    whole = float(m.group(2) or 0)
    part = m.group(3) or ""
    return whole + (_FRAC[part] if part in _FRAC else float(part or 0))


_NUM = r"([-\u2212\u2013]?\d+(?:\.\d+)?)\s*(?:%|per\s*cent|percent)"
#: The sentence of the decision itself, in each bank's own fixed form. A hold matches none of them (the
#: PBoC restates its rate every month, and an unchanged rate is ignored by apply_decision).
_STATEMENT_RATE = {
    "AU": r"decided\s+to\s+(?:increase|raise|lower|decrease|reduce|cut)\s+the\s+cash\s+rate\s+target\s+by\s+"
          r"[^.]{0,40}?\s+to\s+" + _NUM,
    "CH": r"(?:lower|rais|cut|reduc|increas)(?:s|es|ts|ing|ting)?\s+(?:the\s+)?SNB\s+policy\s+rate\s+"
          r"(?:by\s+\d+(?:\.\d+)?\s+(?:percentage\s+points?|basis\s+points)\s+)?to\s+" + _NUM,
    "CN": r"one-year\s+LPR\s+is\s+" + _NUM,
}


def statement_rate(code: str, excerpt: str):
    """The new rate the opening of a bank's statement names, or None."""
    if code == "JP":
        return guideline_rate(excerpt)
    m = __import__("re").search(_STATEMENT_RATE[code], (excerpt or "")[:600], __import__("re").I)
    return float(m.group(1).replace("\u2212", "-").replace("\u2013", "-")) if m else None


def guideline_rate(excerpt: str):
    """The call-rate target a Bank of Japan statement names, or None. A hold statement names the
    unchanged rate, which apply_decision ignores because it equals the last value."""
    m = _GUIDELINE_RATE.search(excerpt or "")
    return float(m.group(1)) if m else None


def apply_decision(code: str, series: list[tuple[str, float]], dec: dict):
    """Append the bank's own announced rate when its decision is newer than the rate data.
    Only for DECISION_TOPUP banks, only a change of at most one point, and only when the
    announcement is on or after the series' last date; the feed's own later print wins."""
    if code not in DECISION_TOPUP or not series or not dec.get("announced"):
        return series, None
    ann = str(dec["announced"])[:10]
    last_d, last_v = series[-1]
    new = (statement_rate(code, dec.get("excerpt") or "") if code in DECISION_FROM_EXCERPT
           else decision_rate(dec.get("title") or ""))
    if new is None or ann < last_d or abs(new - last_v) < 1e-9 or abs(new - last_v) > 1.0:
        return series, None
    # Same day as the feed's last print (the feed carried the old rate for announcement day):
    # the announced rate replaces it, so the sparkline never holds two values for one date.
    head = series[:-1] if ann == last_d else series
    return head + [(ann, new)], ann


#: The ECB announces on a Thursday and its new rate takes effect the next Wednesday. For those days
#: the rate in force is still the old one, so the row must also say what has been decided: on
#: 2026-12-22 it read "2.50%, last move Sep 2026" beside the 2026-12-17 increase to 2.75%
#: (Econvitals patrol). The deposit facility is the first of the three rates the statement lists.
PENDING_BANKS = {"XM"}
_ECB_EFFECT = __import__("re").compile(
    r"interest\s+rates?\s+on\s+the\s+deposit\s+facility[^.]*?\bto\s+(-?\d+(?:\.\d+)?)\s*%"
    r".{0,120}?with\s+effect\s+from\s+(\d{1,2})\s+([A-Z][a-z]+)\s+(\d{4})",
    __import__("re").S)


def pending_move(code: str, text: str, rate: float, today: date):
    """{rate, rate_display, delta_bps, direction, effective} for a decided move that is not yet in
    force, or None: a hold, a move already in effect, or a statement not in the known form."""
    m = _ECB_EFFECT.search(text or "") if code in PENDING_BANKS else None
    if not m:
        return None
    try:
        eff = datetime.strptime(f"{m.group(2)} {m.group(3)} {m.group(4)}", "%d %B %Y").date()
    except ValueError:
        return None
    new = float(m.group(1))
    delta = round((new - rate) * 100)
    if eff <= today or not delta or abs(delta) > 100:
        return None
    return {"rate": new, "rate_display": fmt_rate(new), "delta_bps": delta,
            "direction": "up" if delta > 0 else "down", "effective": eff.isoformat()}


def decision_for_rate(code: str, decisions: dict, prior: dict) -> dict:
    """This run's decision for the bank, or — when its feed did not answer — the prior run's,
    which is the one the page keeps showing (main(): a failed feed keeps the prior decision)."""
    dec = decisions.get(code) or {}
    if dec.get("announced"):
        return dec
    return (prior.get(code) or {}).get("decision") or {}


def apply_manual(code: str, spec: dict, series: list[tuple[str, float]]):
    """Splice a hand-entered rate onto the BIS history for one bank.

    `manual_rate` in cb_matrix_config.yaml carries `value`, `date` (the decision date — the
    RBI's moves take effect the same day, as BIS records them) and `source`, plus `verified`,
    the day the bank's own page was last read showing that value. The entry is used ONLY
    while it is newer than BIS: the moment BIS's last date reaches it, it is ignored and the
    row goes back to BIS untouched, so a stale block retires itself. The move is appended at
    its date and held flat through `verified`, so the row's "through" date is the day a human
    last checked it — not today, which nobody checked.
    """
    m = spec.get("manual_rate")
    if not m:
        return series, None
    date, value = str(m["date"]), float(m["value"])
    verified = str(m.get("verified") or date)
    bis_date = series[-1][0]
    if date <= bis_date:
        print(f"[{code}] the series already runs past the hand entry ({bis_date} >= {date}, "
              f"from BIS or the bank's own source); ignoring manual_rate — delete it from the "
              f"config", file=sys.stderr)
        return series, None
    pts = [(date, value)]
    if verified > date:
        pts.append((verified, value))
    return series + pts, {
        "label": str(m.get("source") or "Entered by hand from the central bank's own release"),
        "url": str(m.get("source_url") or ""),
        "date": date,
        "through": pts[-1][0],
    }


def manual_age_days(spec: dict, today: date):
    """Days since a bank's hand entry was last verified (its `verified`, else its `date`);
    None when the bank has no manual_rate."""
    m = spec.get("manual_rate")
    if not m:
        return None
    v = m.get("verified") or m.get("date")
    v = v if isinstance(v, date) else date.fromisoformat(str(v))
    return (today - v).days


def stale_manual_entries(cfg: dict, today: date, limit_days: int = STALE_AFTER_DAYS) -> list[dict]:
    """Every hand entry older than `limit_days` (strictly: 75 days old is still fresh, 76 is
    stale), as {code, name, verified, age_days}. Pure — reads only the config dict."""
    out = []
    for spec in cfg.get("banks", []):
        age = manual_age_days(spec, today)
        if age is not None and age > limit_days:
            m = spec["manual_rate"]
            out.append({"code": spec["code"], "name": spec["name"],
                        "verified": str(m.get("verified") or m.get("date")), "age_days": age})
    return out


def fallen_back_rows(banks: list[dict], today: date, fast: dict | None = None,
                     limit_days: int = FEED_FALLBACK_AFTER_DAYS) -> list[dict]:
    """Rows in a built data.json whose bank HAS a fast source but was served by BIS this run
    (not fast, not a hand entry), with BIS's last observation more than `limit_days` old —
    the feed failed and BIS is stale. {code, name, source, as_of, age_days}. Pure."""
    fast = fast if fast is not None else fast_sources.FAST
    out = []
    for b in banks:
        if b.get("code") not in fast or b.get("fast") or b.get("manual") or not b.get("as_of"):
            continue
        age = (today - date.fromisoformat(str(b["as_of"]))).days
        if age > limit_days:
            out.append({"code": b["code"], "name": b.get("name", b["code"]),
                        "source": fast[b["code"]][0], "as_of": str(b["as_of"]), "age_days": age})
    return out


def hand_text_expired(edited, last_move_date: str | None, today: date, date_key: str,
                      max_age_days: int = DESK_VIEW_MAX_AGE_DAYS):
    """Why a piece of hand-written config text dated `edited` should no longer be used, or
    None while it stands: undated, written before the bank's most recent policy decision (its
    last-move date from the rate history), or more than `max_age_days` old (60 days old still
    stands, 61 does not). Pure."""
    if not edited:
        return f"undated — no {date_key}"
    ed = edited if isinstance(edited, date) else date.fromisoformat(str(edited))
    if last_move_date and ed < date.fromisoformat(str(last_move_date)):
        return (f"written {ed.isoformat()}, before the bank's latest decision on "
                f"{last_move_date}")
    age = (today - ed).days
    if age > max_age_days:
        return f"written {ed.isoformat()}, {age} days ago (limit {max_age_days})"
    return None


def desk_view_expired(spec: dict, last_move_date: str | None, today: date,
                      max_age_days: int = DESK_VIEW_MAX_AGE_DAYS):
    """Why a bank's hand-written `next_move` should no longer be shown, or None while it stands
    (dated by `next_move_edited`)."""
    if not spec.get("next_move"):
        return None
    return hand_text_expired(spec.get("next_move_edited"), last_move_date, today,
                             "next_move_edited", max_age_days)


def override_expired(spec: dict, last_move_date: str | None, today: date,
                     max_age_days: int = DESK_VIEW_MAX_AGE_DAYS):
    """Why a bank's hand-set `phase_override` should be dropped so the rule speaks, or None
    while it stands (dated by `phase_override_edited`)."""
    if not spec.get("phase_override"):
        return None
    return hand_text_expired(spec.get("phase_override_edited"), last_move_date, today,
                             "phase_override_edited", max_age_days)


def resolve_phase(spec: dict, mv, today: date, lookback_months: int):
    """(phase, phase_source, expired_override_reason): the override while it stands, else the
    rule — classify_phase on the last move. Pure; what main() publishes for the pill."""
    reason = override_expired(spec, mv["date"] if mv else None, today)
    if spec.get("phase_override") and not reason:
        return str(spec["phase_override"]), "override", None
    return classify_phase(mv, today.isoformat(), lookback_months), "auto", reason


def expired_desk_views(banks: list[dict]) -> list[dict]:
    """Rows in a built data.json whose next-move cell is 'Review pending' — the build withheld
    an expired desk view. {code, name, edited, was, reason}. Pure."""
    out = []
    for b in banks:
        nm = b.get("next_move") or {}
        if nm.get("kind") == "pending":
            out.append({"code": b.get("code"), "name": b.get("name", b.get("code")),
                        "edited": nm.get("edited", ""), "was": nm.get("was", ""),
                        "reason": nm.get("reason", "")})
    return out


def expired_overrides(banks: list[dict]) -> list[dict]:
    """Rows whose phase override the build dropped as expired (the pill shows the rule's
    phase; the row carries `override_expired`). {code, name, edited, was, reason}. Pure."""
    out = []
    for b in banks:
        ov = b.get("override_expired")
        if ov:
            out.append({"code": b.get("code"), "name": b.get("name", b.get("code")), **ov})
    return out


def review_pending(banks: list[dict]) -> list[str]:
    """Bank codes with any expired hand-written text — what the daily ops mail reads from
    meta.review_pending. Sorted, unique."""
    codes = {e["code"] for e in expired_desk_views(banks)} | {e["code"] for e in expired_overrides(banks)}
    return sorted(c for c in codes if c)


def check_stale(cfg: dict | None = None, today: date | None = None,
                banks: list[dict] | None = None) -> int:
    """`build.py --check-stale`, the workflow's last step (after the publish): 0 when every hand
    entry is fresh and every bank with its own fast source was served by it or by a current
    BIS; 1 — naming the bank and the dates — when a hand entry is older than STALE_AFTER_DAYS
    or a fast-sourced bank fell back to a BIS observation older than FEED_FALLBACK_AFTER_DAYS.
    Those are DATA-correctness failures and GitHub's failure email is their alarm. Expired desk
    views and overrides are NOT failures: the page already says "Review pending" / shows the
    rule, so they are only counted here and named in meta.review_pending, which the daily ops
    mail reads (jobhost-ops ops_health.check_stance_review_pending)."""
    cfg = cfg if cfg is not None else yaml.safe_load(CONFIG.read_text())
    today = today or datetime.now(timezone.utc).date()
    if banks is None:
        banks = json.loads(OUT.read_text()).get("banks", []) if OUT.exists() else []
    stale = stale_manual_entries(cfg, today)
    fell = fallen_back_rows(banks, today)
    pending = review_pending(banks)
    hands = [s for s in cfg.get("banks", []) if s.get("manual_rate")]
    fed = [b for b in banks if b.get("code") in fast_sources.FAST]
    note = (f"review pending (not a failure; the ops mail reports it): {', '.join(pending)}"
            if pending else "no hand-written text pending review")
    if not stale and not fell:
        print(f"hand entries fresh: {len(hands)} checked, none older than {STALE_AFTER_DAYS} days; "
              f"fast sources: {len(fed)} banks checked, none on a BIS observation older than "
              f"{FEED_FALLBACK_AFTER_DAYS} days; {note} (today {today.isoformat()})")
        return 0
    for e in stale:
        print(f"STALE HAND ENTRY: {e['name']} ({e['code']}) — manual_rate last verified "
              f"{e['verified']}, {e['age_days']} days ago (limit {STALE_AFTER_DAYS}). Re-read the "
              f"bank's own page, update `verified` (and value/date if it moved) in "
              f"cb_matrix_config.yaml; the work order is in NEXT.md.", file=sys.stderr)
    for e in fell:
        print(f"FEED DOWN: {e['name']} ({e['code']}) — its own source ({e['source']}) did not "
              f"serve this run and the row fell back to BIS, whose last observation is "
              f"{e['as_of']}, {e['age_days']} days old (limit {FEED_FALLBACK_AFTER_DAYS}). The "
              f"page publishes that stale value with its date; see the build step's stderr for "
              f"why the source failed (a refused fetch, a changed page, a basis mismatch).",
              file=sys.stderr)
    print(note, file=sys.stderr)
    return 1


# -------------------------------------------------------------------------- meetings
def load_meetings(path: Path = MEETINGS) -> dict:
    """meetings.yaml → {code: {"dates": [iso...], "rule", "source_url", "note"}}; PyYAML reads the
    dates as date objects, so they are normalized to ISO strings here."""
    if not path.exists():
        return {}
    raw = yaml.safe_load(path.read_text()) or {}
    out = {}
    for code, b in (raw.get("banks") or {}).items():
        dates = sorted(str(d) for d in (b.get("dates") or []))
        out[str(code)] = {"dates": dates, "rule": b.get("rule"), "source_url": b.get("source_url"),
                          "note": b.get("note"), "fetched": str(raw.get("fetched") or ""),
                          "next_schedule_due": str(b.get("next_schedule_due") or "")}
    return out


def lpr_20th(today: date) -> str:
    """The PBoC's Loan Prime Rate is fixed on the 20th of each month, or the next business day
    (weekends only — Chinese public holidays are not modeled, so a holiday month can read a day or
    two early)."""
    y, m = today.year, today.month
    for _ in range(2):
        d = date(y, m, 20)
        while d.weekday() >= 5:
            d += timedelta(days=1)
        if d >= today:
            return d.isoformat()
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return date(y, m, 20).isoformat()


def next_meeting_for(code: str, meetings: dict, today: date) -> dict | None:
    """{"date", "days_until", "source": "calendar"|"rule", "source_url", "calendar_through"} or
    None when the calendar has nothing ahead for the bank."""
    m = meetings.get(code)
    if not m:
        return None
    t = today.isoformat()
    if m.get("rule") == "lpr_20th":
        d = lpr_20th(today)
        return {"date": d, "days_until": (date.fromisoformat(d) - today).days, "source": "rule",
                "source_url": m.get("source_url"), "calendar_through": None, "note": m.get("note")}
    ahead = [d for d in m["dates"] if d >= t]
    if not ahead:
        return None
    return {"date": ahead[0], "days_until": (date.fromisoformat(ahead[0]) - today).days,
            "source": "calendar", "source_url": m.get("source_url"),
            "calendar_through": m["dates"][-1], "note": m.get("note")}


def calendar_running_out(meetings: dict, today: date, runway_days: int = CALENDAR_RUNWAY_DAYS) -> list[dict]:
    """Banks whose listed dates end within `runway_days` of today (or hold no future date at
    all), excluding rule-based banks. {code, through, days_left}.

    A bank whose listed dates run to the END of the schedule it has published is not flagged
    before its `next_schedule_due` (meetings.yaml): there is nothing to copy yet. The RBI
    publishes a fiscal year's MPC dates in late March, so from early December the 60-day runway
    asked daily for dates that did not exist (2026-12-08). Past that date the flag returns."""
    out = []
    for code, m in meetings.items():
        if m.get("rule"):
            continue
        due = m.get("next_schedule_due") or ""
        if due and today.isoformat() < due:
            continue
        through = m["dates"][-1] if m["dates"] else None
        days_left = (date.fromisoformat(through) - today).days if through else -1
        if days_left < runway_days:
            out.append({"code": code, "through": through, "days_left": days_left})
    return out


# ----------------------------------------------------------------------------- derive
def change_points(series: list[tuple[str, float]]) -> list[tuple[str, float]]:
    """First obs + every date where the level changes (the full step path)."""
    pts: list[tuple[str, float]] = []
    last = None
    for d, v in series:
        if last is None or v != last:
            pts.append((d, v))
            last = v
    return pts


def last_move(series: list[tuple[str, float]]):
    """Most recent change: {date, delta_bps, direction} or None if flat throughout."""
    pts = change_points(series)
    if len(pts) < 2:
        return None
    (d_prev, v_prev), (d_cur, v_cur) = pts[-2], pts[-1]
    delta = round((v_cur - v_prev) * 100)
    return {
        "date": d_cur,
        "delta_bps": delta,
        "direction": "up" if delta > 0 else "down",
    }


def months_between(iso_a: str, iso_b: str) -> float:
    a = datetime.strptime(iso_a, "%Y-%m-%d").date()
    b = datetime.strptime(iso_b, "%Y-%m-%d").date()
    return abs((b - a).days) / 30.44


def ytd_change(series):
    """Basis points since the start of the year the newest READING is dated in, not today's year:
    on 2027-01-01 rows still dated December 30 all read "YTD 0 bp" beside a year's worth of moves."""
    as_of, rate = series[-1]
    base = value_on_or_before(series, f"{as_of[:4]}-01-01")
    return round((rate - base) * 100) if base is not None else None


def value_on_or_before(series, iso: str):
    out = None
    for d, v in series:
        if d <= iso:
            out = v
        else:
            break
    return out


def classify_phase(mv, today: str, lookback_months: int) -> str:
    """Cycle phase from the last move's size and recency."""
    if mv is None:
        return "Paused"
    age = months_between(mv["date"], today)
    if age <= lookback_months:
        return "Cutting" if mv["delta_bps"] < 0 else "Hiking"
    if age <= 12:
        return "On Hold"
    return "Paused"


def fmt_rate(v: float) -> str:
    return f"{v:.2f}%"


def fed_range(mid: float) -> str:
    return f"{mid - 0.125:.2f}–{mid + 0.125:.2f}%"  # 25bp band around the midpoint


def fmt_month(iso: str) -> str:
    return datetime.strptime(iso, "%Y-%m-%d").strftime("%b %Y")


def fmt_bps(n: int) -> str:
    if n == 0:
        return "0 bp"
    return f"{'+' if n > 0 else '−'}{abs(n)} bp"


# The automatic lean is a DESCRIPTION of where the rule puts the bank, never a forecast: a single
# September hike must not make the matrix say "further hikes likely" (it did until 2026-10-25).
# What the desks and markets expect lives in desk.json and the `market` field.
AUTO_LEAN = {
    "Cutting": "In a cutting cycle (rule)",
    "Hiking": "In a hiking cycle (rule)",
    "On Hold": "On hold (rule)",
    "Paused": "Long pause (rule)",
}


# ----------------------------------------------------------------------------- main
def dated_feed_errors(errors: list[dict], prior: list[dict], now: str) -> list[dict]:
    """Each feed error with the build it first appeared in (`since`), carried from the last
    build while the feed stays down. A bank that refuses one build is usually back by the next
    (the RBA, 2026-10-30, after twenty clean builds), so the 6:10 mail reports only a feed that
    has stayed down (ops_health.check_stance_builder_flags)."""
    first = {e.get("code"): e.get("since") for e in prior if isinstance(e, dict)}
    return [{**e, "since": first.get(e.get("code")) or now} for e in errors]


def policy_table(banks: list[dict], extra: dict, generated_at: str) -> dict:
    """The one table of policy rates (RATES), from the page's own rows plus TABLE_ONLY's records."""
    out = {}
    for b in banks:
        mv, pend = b.get("last_move") or {}, b.get("pending_move")
        rec = {"code": b["code"], "bank": b["name"], "rate": b["rate"], "display": b["rate_display"],
               "as_of": b["as_of"], "last_move": mv.get("date"), "move_bps": mv.get("delta_bps"),
               "pending": {k: pend[k] for k in ("rate", "effective")} if pend else None,
               "source": b["as_of_source"], "manual": b["manual"]}
        if b["code"] == "US":         # `rate` is the midpoint; the target range is what is printed
            rec["lower"], rec["upper"] = round(b["rate"] - 0.125, 3), round(b["rate"] + 0.125, 3)
        out[b["country"]] = rec
    out.update(extra)
    return {"generated_at": generated_at,
            "about": "Policy rates in force, one row per economy; `pending` is a decided move and the day "
                     "it takes effect. Built by builders/central-bank-stance/build.py.",
            "rates": out}


def table_only_rates() -> dict:
    """{country: record} for the banks in the table but not on the page. BIS checked against the bank's
    own series, as for the twelve; with BIS down the bank's series alone; with both down the record
    the last run published."""
    out = {}
    try:
        prior = json.loads(RATES.read_text()).get("rates") or {}
    except Exception:  # noqa: BLE001
        prior = {}
    for code, country, bank in TABLE_ONLY:
        label, fn = fast_sources.TABLE_ONLY[code]
        try:
            try:
                series, fast = apply_fast(code, fetch_series(code))
            except Exception as e:  # noqa: BLE001
                print(f"[{code}] BIS fetch failed ({e!r}); the bank's own series alone", file=sys.stderr)
                series, fast = fn(fast_sources.lookback_start(400)), {"label": label}
            as_of, rate = series[-1]
        except Exception as e:  # noqa: BLE001
            print(f"[{code}] no policy rate this run ({e!r}); the last one stands", file=sys.stderr)
            if prior.get(country):
                out[country] = prior[country]
            continue
        mv = last_move(series) or {}
        out[country] = {"code": code, "bank": bank, "rate": round(rate, 3), "display": fmt_rate(rate),
                        "as_of": as_of, "last_move": mv.get("date"), "move_bps": mv.get("delta_bps"),
                        "pending": None, "manual": False,
                        "source": fast["label"] if fast else "BIS — Central bank policy rates (WS_CBPOL)"}
    return out


def main() -> None:
    cfg = yaml.safe_load(CONFIG.read_text())
    lookback = int(cfg.get("lookback_months", 6))
    today = datetime.now(timezone.utc).date().isoformat()

    # prior snapshot, used to keep a row alive if a single fetch fails this run
    prior = {}
    prior_feed_errors = []
    if OUT.exists():
        try:
            prior_doc = json.loads(OUT.read_text())
            prior = {b["code"]: b for b in prior_doc.get("banks", [])}
            prior_feed_errors = (prior_doc.get("meta") or {}).get("feed_errors") or []
        except Exception:  # noqa: BLE001
            prior = {}

    meetings = load_meetings()
    try:
        market_all = markets_mod.all_markets(today=date.fromisoformat(today))
    except Exception as e:  # noqa: BLE001 — the module never raises, but the matrix must not die on it
        print(f"markets: all_markets failed ({e!r}); no market layer this run", file=sys.stderr)
        market_all = {}
    try:
        diffusion = diffusion_mod.build_diffusion(today=date.fromisoformat(today))
    except Exception as e:  # noqa: BLE001
        print(f"diffusion: build_diffusion failed ({e!r}); keeping the prior index", file=sys.stderr)
        diffusion = None
    if (not diffusion or not diffusion.get("months")) and OUT.exists():
        try:  # a BIS hiccup must not blank a 26-year series on the page: carry the last good one
            diffusion = json.loads(OUT.read_text()).get("diffusion") or diffusion
        except Exception:  # noqa: BLE001
            pass
    try:
        decisions = feeds_mod.all_decisions(today=date.fromisoformat(today))
    except Exception as e:  # noqa: BLE001
        print(f"feeds: all_decisions failed ({e!r}); keeping prior decisions", file=sys.stderr)
        decisions = {}
    feed_errors = []
    statements = {}
    banks_out = []
    as_of_dates = []
    manual_entries = []
    for spec in cfg["banks"]:
        code = spec["code"]
        carried = None          # the last build's row, when its rate history stands in this run
        try:
            series = fetch_series(code)
            if not series:
                raise ValueError("empty series")
        except Exception as e:  # noqa: BLE001
            series = prior_series(prior.get(code))
            print(f"[{code}] BIS fetch failed ({e!r}); "
                  + (f"rate history carried from the last build ({series[-1][0]})" if series
                     else "no earlier build to carry"), file=sys.stderr)
            if not series:
                continue
            carried = prior[code]

        series, fast = apply_fast(code, series)
        kept = prior_fast_row(code, fast, series, prior)
        if kept:
            print(f"[{code}] fast source did not answer; keeping the prior row "
                  f"({kept.get('rate')} as of {kept.get('as_of')}) over BIS's {series[-1][0]}",
                  file=sys.stderr)
            series, carried = prior_series(kept) or series, kept
        series, manual = apply_manual(code, spec, series)
        # A feed that refused this run (the RBNZ answers 403 to scripts more often than not) still
        # has its last decision on the page from the prior run; the rate must agree with it.
        series, topped = apply_decision(code, series, decision_for_rate(code, decisions, prior))
        if manual:
            manual_entries.append({"code": code, "name": spec["name"], "date": manual["date"],
                                   "through": manual["through"], "source": manual["label"],
                                   "source_url": manual["url"]})
        as_of, rate = series[-1]
        as_of_dates.append(as_of)
        # A carried history starts in 2023; a bank flat since then keeps the last move it had.
        mv = last_move(series) or ({k: carried["last_move"][k] for k in ("date", "delta_bps", "direction")}
                                   if carried and carried.get("last_move") else None)

        phase, phase_source, ov_reason = resolve_phase(spec, mv, date.fromisoformat(today), lookback)
        override_dropped = ({"edited": str(spec.get("phase_override_edited", "") or ""),
                             "was": str(spec["phase_override"]), "reason": ov_reason}
                            if ov_reason else None)

        ytd_bps = ytd_change(series)

        if spec.get("next_move"):
            edited = str(spec.get("next_move_edited", "") or "")
            reason = desk_view_expired(spec, mv["date"] if mv else None, date.fromisoformat(today))
            if reason:
                # Never publish stale hand text: the cell says so, the alarm says who.
                next_move = {"text": "Review pending", "kind": "pending", "edited": edited,
                             "was": str(spec["next_move"]), "reason": reason}
            else:
                next_move = {"text": str(spec["next_move"]), "kind": "desk", "edited": edited}
        else:
            next_move = {"text": AUTO_LEAN[phase], "kind": "auto", "edited": ""}

        # step path for the sparkline: change-points within the on-page window,
        # always anchored by a starting point and the latest reading
        cutoff = f"{int(today[:4]) - HIST_YEARS_ON_PAGE}-01-01"
        win = [(d, v) for d, v in series if d >= cutoff] or series[-2:]
        if carried and win[0][0] > cutoff and value_on_or_before(series, cutoff) is not None:
            win.insert(0, (cutoff, value_on_or_before(series, cutoff)))   # steps, not days: keep the opening level
        path = change_points(win)
        if path[-1][0] != win[-1][0]:
            path.append(win[-1])

        # The bank's own latest DECISION release (feeds.py). A feed that would not read this run
        # keeps the prior run's decision on the page and is named in meta.feed_errors.
        dec = decisions.get(code) or {}
        if dec.get("announced"):
            decision = {k: dec.get(k) for k in ("announced", "title", "url", "excerpt", "source_url",
                                                 "label", "note", "items_seen", "fetched_at")}
            decision["error"] = None
            if dec.get("text") or dec.get("excerpt"):
                statements[code] = {"bank": spec["name"], "announced": dec["announced"],
                                    "title": dec.get("title"), "url": dec.get("url"),
                                    "text": dec.get("text") or dec.get("excerpt"), "note": dec.get("note")}
        else:
            err = dec.get("error") or "no decision found"
            feed_errors.append({"code": code, "error": err})
            decision = dict((prior.get(code) or {}).get("decision") or {}) or {
                "announced": None, "title": None, "url": None, "excerpt": None,
                "source_url": dec.get("source_url"), "label": dec.get("label")}
            decision["error"] = err
            decision["fetched_at"] = dec.get("fetched_at")
        pending = pending_move(code, dec.get("text") or dec.get("excerpt") or "", rate,
                               date.fromisoformat(today))
        if pending is None and not dec.get("announced"):       # feed down: keep the prior run's
            was = (prior.get(code) or {}).get("pending_move")
            pending = was if was and str(was.get("effective")) > today and was.get("rate") != rate else None
        mv_display = None
        if mv:
            arrow = "▲" if mv["direction"] == "up" else "▼"
            mv_display = f"{arrow} {abs(mv['delta_bps'])} bp · {fmt_month(mv['date'])}"

        banks_out.append({
            "code": code,
            "name": spec["name"],
            "country": spec["country"],
            "flag": spec["flag"],
            "instrument": spec["instrument"],
            "rate": round(rate, 3),
            "rate_display": fed_range(rate) if code == "US" else fmt_rate(rate),
            "as_of": as_of,
            "as_of_source": (f"{spec['name']} — decision announced {topped}" if topped else
                             fast["label"] if fast else manual["label"] if manual else
                             carried["as_of_source"] if carried and carried.get("as_of_source") else
                             "BIS — Central bank policy rates (WS_CBPOL)"),
            "fast": bool(fast or (carried and carried.get("fast") and not manual)),
            "manual": bool(manual),
            "last_move": (mv | {"display": mv_display}) if mv else None,
            "pending_move": pending,
            "phase": phase,
            "phase_source": phase_source,
            "override_expired": override_dropped,
            "ytd_bps": ytd_bps,
            "ytd_display": fmt_bps(ytd_bps) if ytd_bps is not None else "—",
            "next_move": next_move,
            "decision": decision,
            "next_meeting": next_meeting_for(code, meetings, date.fromisoformat(today)),
            "market": market_all.get(code),
            "path": [{"date": d, "value": round(v, 3)} for d, v in path],
        })

    tally = {"Cutting": 0, "On Hold": 0, "Hiking": 0, "Paused": 0}
    for b in banks_out:
        tally[b["phase"]] = tally.get(b["phase"], 0) + 1

    generated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    payload = {
        "meta": {
            "generated_at": generated_at,
            "title": "Global Central Bank Stance Matrix",
            "source": "BIS — Central bank policy rates (WS_CBPOL), daily, end of period",
            "fast_sources": [lbl for lbl, _ in fast_sources.FAST.values()],
            "manual_entries": manual_entries,
            "desk_view_max_age_days": DESK_VIEW_MAX_AGE_DAYS,
            "desk_views_expired": expired_desk_views(banks_out),
            "overrides_expired": expired_overrides(banks_out),
            "review_pending": review_pending(banks_out),
            "feed_errors": dated_feed_errors(feed_errors, prior_feed_errors, generated_at),
            "feed_sources": {c: f.get("label") for c, f in feeds_mod.FEEDS.items()},
            "meetings_fetched": next((m.get("fetched") for m in meetings.values()), None),
            "calendar_running_out": calendar_running_out(meetings, date.fromisoformat(today)),
            "market_sources": sorted({s["source"] for b in banks_out
                                      for s in ((b.get("market") or {}).get("sources") or [])}),
            "source_url": SOURCE_URL,
            "lookback_months": lookback,
            "note": ("Cycle phase is a transparent heuristic derived from the size and "
                     "recency of each bank's last policy-rate change, not an official "
                     "central-bank characterization. “Next move” is either the editor's "
                     "dated desk view or an automatic lean from the phase; hand entries and "
                     "desk views are set by the editor, and BIS publishes no forward path."),
        },
        "summary": {
            # over the rows the page shows; an empty date here printed "Data through —" (2026-12-24)
            "as_of": max(as_of_dates) if as_of_dates else None,
            "as_of_min": min(as_of_dates) if as_of_dates else None,
            "total": len(banks_out),
            "cutting": tally["Cutting"],
            "hold": tally["On Hold"] + tally["Paused"],
            "hiking": tally["Hiking"],
            "paused": tally["Paused"],
        },
        "banks": banks_out,
        "diffusion": diffusion,
    }

    OUT.write_text(json.dumps(payload, indent=2, ensure_ascii=False))
    RATES.write_text(json.dumps(policy_table(banks_out, table_only_rates(), generated_at),
                                indent=1, ensure_ascii=False) + "\n")
    # statements.json keeps the previous text for a bank whose feed failed this run, so the desk
    # job always has something to summarize and never re-summarizes an unchanged statement.
    prior_st = {}
    if STATEMENTS.exists():
        try:
            prior_st = (json.loads(STATEMENTS.read_text()).get("banks") or {})
        except Exception:  # noqa: BLE001
            prior_st = {}
    merged = {c: statements.get(c) or prior_st.get(c) for c in sorted(set(statements) | set(prior_st))}
    STATEMENTS.write_text(json.dumps({"generated_at": payload["meta"]["generated_at"],
                                      "banks": {c: v for c, v in merged.items() if v}},
                                     indent=1, ensure_ascii=False))
    for e in feed_errors:
        print(f"WARNING feed: {e['code']} — {e['error']}", file=sys.stderr)
    # Publish regardless — the row is dated on the page — but say so; --check-stale fails the run.
    for e in stale_manual_entries(cfg, date.fromisoformat(today)):
        print(f"WARNING stale hand entry: {e['name']} ({e['code']}) verified {e['verified']}, "
              f"{e['age_days']} days ago", file=sys.stderr)
    for e in fallen_back_rows(banks_out, date.fromisoformat(today)):
        print(f"WARNING feed down: {e['name']} ({e['code']}) fell back to BIS at {e['as_of']}, "
              f"{e['age_days']} days old", file=sys.stderr)
    for e in expired_desk_views(banks_out):
        print(f"WARNING desk view expired: {e['name']} ({e['code']}) \"{e['was']}\" "
              f"(edited {e['edited'] or 'undated'}) — {e['reason']}; published as Review pending",
              file=sys.stderr)
    for e in expired_overrides(banks_out):
        print(f"WARNING phase override expired: {e['name']} ({e['code']}) \"{e['was']}\" "
              f"(edited {e['edited'] or 'undated'}) — {e['reason']}; dropped, the rule speaks",
              file=sys.stderr)
    for e in payload["meta"]["calendar_running_out"]:
        print(f"WARNING calendar running out: {e['code']} listed through {e['through'] or 'nothing ahead'} "
              f"({e['days_left']} days left; limit {CALENDAR_RUNWAY_DAYS})", file=sys.stderr)
    s = payload["summary"]
    fastn = sum(1 for b in banks_out if b.get("fast"))
    handn = sum(1 for b in banks_out if b.get("manual"))
    print(f"wrote {OUT.name} — {s['total']} banks "
          f"({s['cutting']} cutting · {s['hold']} on hold · {s['hiking']} hiking) "
          f"as of {s['as_of_min']}–{s['as_of']}; {fastn} on a same-day feed, "
          f"{handn} entered by hand")


if __name__ == "__main__":
    if "--check-stale" in sys.argv[1:]:
        sys.exit(check_stale())
    main()
