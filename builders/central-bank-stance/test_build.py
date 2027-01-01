#!/usr/bin/env python3
"""The stance-matrix builder's guards: the RBI fast source's parses (on saved copies of the
RBI's pages, fixtures/), the Fed's target range off the Board's own openmarket.htm (a saved copy,
fixtures/fomc_openmarket.htm, read 2026-11-15) and its FRED fallback, the India fallback order
(RBI -> BIS -> manual_rate), out-of-range rejection, and the 75-day rule for hand-entered rates (stale_manual_entries / check_stale).

Standard library only, no network:  python3 builders/central-bank-stance/test_build.py
"""
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build  # noqa: E402
import fast_sources as fs  # noqa: E402

TODAY = date(2026, 10, 21)
FIX = Path(__file__).resolve().parent / "fixtures"
HOME = (FIX / "rbi_home.html").read_text()
LISTING = {str(n): (FIX / f"rbi_listing_p{n}.html").read_text() for n in range(1, 6)}
RES = {d: (FIX / f"rbi_resolution_{d}.html").read_text()
       for d in ("2026-10-07", "2026-08-05", "2026-06-05", "2026-04-08", "2026-02-06", "2025-12-05")}
FOMC_PAGE = (FIX / "fomc_openmarket.htm").read_text()
PRID = {"63742": "2026-10-07", "63287": "2026-08-05", "62863": "2026-06-05", "62514": "2026-04-08",
        "62169": "2026-02-06", "61749": "2025-12-05"}


def fake_fetch(url: str) -> str:
    """The RBI's pages as saved on 2026-10-21 — no network."""
    if url == fs.RBI_HOME:
        return HOME
    if url.startswith(fs.RBI_LISTING):
        return LISTING[url.partition("?page=")[2] or "1"]
    for prid, d in PRID.items():
        if url.endswith("-" + prid):
            return RES[d]
    raise KeyError(url)


class RBIParses(unittest.TestCase):
    def test_home_page_rate(self):
        self.assertEqual(fs.parse_rbi_home(HOME), 5.50)

    def test_home_page_out_of_range_is_rejected(self):
        with self.assertRaises(ValueError):
            fs.parse_rbi_home(HOME.replace("5.50%", "25.00%"))
        with self.assertRaises(ValueError):
            fs.parse_rbi_home(HOME.replace("Policy Repo Rate", "Something Else"))

    def test_listing_resolutions_newest_first(self):
        items = [x for n in "12345" for x in fs.parse_rbi_listing(LISTING[n])]
        self.assertEqual([d for d, _ in items][:6], ["2026-10-07", "2026-08-05", "2026-06-05", "2026-04-08",
                                                     "2026-02-06", "2025-12-05"])
        self.assertTrue(items[0][1].endswith("-63742"))

    def test_resolution_hike_hold_and_cut(self):
        self.assertEqual(fs.parse_rbi_resolution(RES["2026-10-07"]), ("2026-10-07", 5.50, 5.25))
        self.assertEqual(fs.parse_rbi_resolution(RES["2026-08-05"]), ("2026-08-05", 5.25, 5.25))
        self.assertEqual(fs.parse_rbi_resolution(RES["2026-04-08"]), ("2026-04-08", 5.25, 5.25))
        self.assertEqual(fs.parse_rbi_resolution(RES["2026-02-06"]), ("2026-02-06", 5.25, 5.25))
        self.assertEqual(fs.parse_rbi_resolution(RES["2025-12-05"]), ("2025-12-05", 5.25, 5.50))

    def test_resolution_out_of_range_is_rejected(self):
        with self.assertRaises(ValueError):
            fs.parse_rbi_resolution(RES["2026-10-07"].replace("5.50 per cent", "55.0 per cent"))

    def test_series_back_to_bis_last_date(self):
        s = fs.rbi_in("2026-07-23", fetch=fake_fetch)
        today = date.today().isoformat()
        self.assertEqual(s, [("2026-06-04", 5.25), ("2026-06-05", 5.25), ("2026-08-05", 5.25),
                             ("2026-10-07", 5.50), (today, 5.50)])

    def test_series_walks_back_a_fiscal_year_when_start_is_earlier(self):
        s = fs.rbi_in("2026-01-01", fetch=fake_fetch)
        self.assertEqual(s[:3], [("2025-12-04", 5.50), ("2025-12-05", 5.25), ("2026-02-06", 5.25)])
        self.assertEqual(s[-2], ("2026-10-07", 5.50))

    def test_home_page_must_agree_with_the_latest_resolution(self):
        def fetch(url):
            return HOME.replace("5.50%", "5.75%") if url == fs.RBI_HOME else fake_fetch(url)
        with self.assertRaises(ValueError):
            fs.rbi_in("2026-07-23", fetch=fetch)


class IndiaFallbackOrder(unittest.TestCase):
    BIS = [("2026-07-22", 5.25), ("2026-07-23", 5.25)]

    def with_feed(self, fn):
        saved = fs.FAST["IN"]
        fs.FAST["IN"] = ("RBI (test)", fn)
        return saved

    def tearDown(self):
        fs.FAST["IN"] = ("Reserve Bank of India — Policy Repo Rate (rbi.org.in home page + MPC resolutions)", fs.rbi_in)

    def test_feed_serves_and_the_hand_entry_is_then_ignored(self):
        self.with_feed(lambda start: fs.rbi_in(start, fetch=fake_fetch))
        with redirect_stderr(io.StringIO()):
            s, fast = build.apply_fast("IN", list(self.BIS))
        self.assertEqual(fast["label"], "RBI (test)")
        self.assertEqual(s[-2:], [("2026-10-07", 5.50), (date.today().isoformat(), 5.50)])
        self.assertEqual(build.last_move(s), {"date": "2026-10-07", "delta_bps": 25, "direction": "up"})
        with redirect_stderr(io.StringIO()):
            s2, manual = build.apply_manual("IN", india(verified=TODAY), s)
        self.assertIsNone(manual)
        self.assertEqual(s2, s)

    def test_feed_down_falls_back_to_bis_then_the_hand_entry(self):
        def down(start):
            raise ValueError("rbi.org.in unreachable")
        self.with_feed(down)
        with redirect_stderr(io.StringIO()):
            s, fast = build.apply_fast("IN", list(self.BIS))
        self.assertIsNone(fast)
        self.assertEqual(s, self.BIS)                       # BIS, untouched
        with redirect_stderr(io.StringIO()):
            s2, manual = build.apply_manual("IN", india(verified=TODAY), s)
        self.assertEqual(s2[-2:], [("2026-10-07", 5.50), ("2026-10-21", 5.50)])
        self.assertIn("entered by hand", manual["label"].lower())

    def test_out_of_range_feed_value_falls_back(self):
        def fetch(url):
            return HOME.replace("5.50%", "25.00%") if url == fs.RBI_HOME else fake_fetch(url)
        self.with_feed(lambda start: fs.rbi_in(start, fetch=fetch))
        with redirect_stderr(io.StringIO()):
            s, fast = build.apply_fast("IN", list(self.BIS))
        self.assertIsNone(fast)
        self.assertEqual(s, self.BIS)

    def test_feed_that_disagrees_with_bis_on_its_last_date_is_not_spliced(self):
        self.with_feed(lambda start: [("2026-07-01", 5.75), ("2026-10-07", 5.50), ("2026-10-21", 5.50)])
        with redirect_stderr(io.StringIO()):
            s, fast = build.apply_fast("IN", list(self.BIS))
        self.assertIsNone(fast)
        self.assertEqual(s, self.BIS)

    def test_the_window_reaches_back_to_bis_last_date(self):
        seen = {}
        def feed(start):
            seen["start"] = start
            return [("2026-07-23", 5.25), ("2026-10-21", 5.25)]
        self.with_feed(feed)
        with redirect_stderr(io.StringIO()):
            build.apply_fast("IN", [("2025-01-02", 5.25), ("2025-01-03", 5.25)])
        self.assertEqual(seen["start"], "2025-01-03")


class FedTargetFromTheBoard(unittest.TestCase):
    """fast_sources.parse_fomc_target / fed_us on the Board's page as saved 2026-11-15."""

    def test_every_row_including_the_shaded_ones(self):
        rows = fs.parse_fomc_target(FOMC_PAGE)
        self.assertEqual(len(rows), 60)                    # 2003-06-25 .. 2026-09-17, the Board's count
        self.assertEqual(rows[0], ("2003-06-25", 1.0, 1.0))
        d = dict((r[0], (r[1], r[2])) for r in rows)
        self.assertEqual(d["2008-12-16"], (0.0, 0.25))     # the move to a range ("75-100" bp)
        self.assertEqual(d["2008-04-30"], (2.0, 2.0))      # a `<tr class="alt">` row
        self.assertEqual(d["2015-12-17"], (0.25, 0.5))     # the effective day, not the 16th
        self.assertEqual(d["2020-03-04"], (1.0, 1.25))     # the Board's own 2024 correction (March 4*)
        self.assertEqual(rows[-1], ("2026-09-17", 3.75, 4.0))

    def test_a_dropped_row_breaks_the_chain_and_is_refused(self):
        page = FOMC_PAGE.replace("<td class=\"bold stub\" nowrap=\"nowrap\" scope=\"row\">October 30</td>",
                                 "", 1)
        i = FOMC_PAGE.find("October 30")
        start, end = FOMC_PAGE.rfind("<tr", 0, i), FOMC_PAGE.find("</tr>", i) + len("</tr>")
        with self.assertRaises(ValueError):
            fs.parse_fomc_target(FOMC_PAGE[:start] + FOMC_PAGE[end:])
        with self.assertRaises(ValueError):                # a 3-cell row
            fs.parse_fomc_target(page)

    def test_a_page_without_the_table_heading_is_refused(self):
        with self.assertRaises(ValueError):
            fs.parse_fomc_target(FOMC_PAGE.replace("target federal funds rate or range", "rates"))
        with self.assertRaises(ValueError):
            fs.parse_fomc_target("<html>Service unavailable</html>")

    def test_calendar_day_midpoints_from_start(self):
        rows = fs.parse_fomc_target(FOMC_PAGE)
        s = dict(fs.target_midpoints(rows, "2015-12-15", "2015-12-18"))
        self.assertEqual(s, {"2015-12-15": 0.125, "2015-12-16": 0.125,
                             "2015-12-17": 0.375, "2015-12-18": 0.375})
        s = fs.target_midpoints(rows, "2026-09-15", "2026-11-15")
        self.assertEqual(len(s), 62)
        self.assertEqual(dict(s)["2026-09-16"], 3.625)
        self.assertEqual(dict(s)["2026-09-17"], 3.875)
        with self.assertRaises(ValueError):                # before the page's first row
            fs.target_midpoints(rows, "2002-01-01", "2002-01-05")

    def test_board_first_fred_only_on_failure_and_the_row_says_which(self):
        saved = (fs.fed_us_board, fs.fed_us_fred)
        env = dict(os.environ)
        try:
            fs.fed_us_board = lambda start: [("2026-11-14", 3.875), ("2026-11-15", 3.875)]
            fs.fed_us_fred = lambda start: self.fail("FRED read while the Board answered")
            self.assertEqual(fs.fed_us("2026-11-14")[-1], ("2026-11-15", 3.875))
            self.assertEqual(fs.fed_us.served_by, fs.FED_BOARD_LABEL)

            def down(start):
                raise OSError("HTTP 503")
            fs.fed_us_board = down
            fs.fed_us_fred = lambda start: [("2026-11-15", 3.875)]
            os.environ["FRED_API_KEY"] = "test"
            with redirect_stderr(io.StringIO()):
                self.assertEqual(fs.fed_us("2026-11-14"), [("2026-11-15", 3.875)])
            self.assertEqual(fs.fed_us.served_by, fs.FED_FRED_LABEL)

            os.environ.pop("FRED_API_KEY")
            with self.assertRaises(RuntimeError):
                fs.fed_us("2026-11-14")
        finally:
            fs.fed_us_board, fs.fed_us_fred = saved
            os.environ.clear()
            os.environ.update(env)

    def test_the_spliced_row_credits_the_source_that_served(self):
        saved = fs.FAST["US"]
        def feed(start):
            feed.served_by = "FRED (test)"
            return [("2026-11-10", 3.875), ("2026-11-15", 3.875)]
        try:
            fs.FAST["US"] = (fs.FED_BOARD_LABEL, feed)
            s, fast = build.apply_fast("US", [("2026-11-09", 3.875), ("2026-11-10", 3.875)])
            self.assertEqual(fast["label"], "FRED (test)")
            self.assertEqual(s[-1], ("2026-11-15", 3.875))
        finally:
            fs.FAST["US"] = saved


def cfg(*banks):
    return {"banks": list(banks)}


def india(**manual):
    """India with a hand entry decided 2026-10-07; pass verified=... to date the last check."""
    return {"code": "IN", "name": "Reserve Bank of India",
            "manual_rate": {"value": 5.50, "date": date(2026, 10, 7), **manual}}


class StaleRule(unittest.TestCase):
    def test_limit_is_75_days(self):
        self.assertEqual(build.STALE_AFTER_DAYS, 75)

    def test_verified_today_is_fresh(self):
        self.assertEqual(build.stale_manual_entries(cfg(india(verified=TODAY)), TODAY), [])

    def test_exactly_75_days_is_still_fresh(self):
        c = cfg(india(verified=TODAY - timedelta(days=75)))
        self.assertEqual(build.stale_manual_entries(c, TODAY), [])

    def test_76_days_is_stale_and_names_bank_and_date(self):
        c = cfg(india(verified=TODAY - timedelta(days=76)))
        stale = build.stale_manual_entries(c, TODAY)
        self.assertEqual(len(stale), 1)
        self.assertEqual(stale[0]["code"], "IN")
        self.assertEqual(stale[0]["name"], "Reserve Bank of India")
        self.assertEqual(stale[0]["verified"], (TODAY - timedelta(days=76)).isoformat())
        self.assertEqual(stale[0]["age_days"], 76)

    def test_verified_as_iso_string_is_accepted(self):
        c = cfg(india(verified=(TODAY - timedelta(days=100)).isoformat()))
        self.assertEqual(build.stale_manual_entries(c, TODAY)[0]["age_days"], 100)

    def test_missing_verified_falls_back_to_the_decision_date(self):
        c = cfg(india())  # date 2026-10-07, no verified
        self.assertEqual(build.manual_age_days(c["banks"][0], TODAY), 14)
        self.assertEqual(build.stale_manual_entries(c, date(2027, 1, 1)), [{
            "code": "IN", "name": "Reserve Bank of India", "verified": "2026-10-07", "age_days": 86}])

    def test_banks_without_a_hand_entry_are_ignored(self):
        c = cfg({"code": "US", "name": "Federal Reserve"}, india(verified=TODAY - timedelta(days=200)))
        self.assertEqual([e["code"] for e in build.stale_manual_entries(c, TODAY)], ["IN"])
        self.assertIsNone(build.manual_age_days({"code": "US", "name": "Federal Reserve"}, TODAY))

    def test_check_stale_exit_codes_and_message(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc_fresh = build.check_stale(cfg(india(verified=TODAY)), TODAY, banks=[])
            rc_stale = build.check_stale(cfg(india(verified=TODAY - timedelta(days=90))), TODAY, banks=[])
        self.assertEqual(rc_fresh, 0)
        self.assertEqual(rc_stale, 1)
        self.assertIn("hand entries fresh", out.getvalue())
        msg = err.getvalue()
        self.assertIn("STALE HAND ENTRY: Reserve Bank of India (IN)", msg)
        self.assertIn((TODAY - timedelta(days=90)).isoformat(), msg)
        self.assertIn("90 days ago", msg)

    # ---- the 45-day rule: a fast-sourced bank left on a stale BIS observation ----
    def row(self, code, as_of, fast=False, manual=False, name=None):
        return {"code": code, "name": name or code, "as_of": as_of, "fast": fast, "manual": manual}

    def test_fast_sourced_bank_on_stale_bis_is_flagged_with_source_and_date(self):
        rows = [self.row("IN", "2026-07-23", name="Reserve Bank of India")]
        fell = build.fallen_back_rows(rows, TODAY)
        self.assertEqual(len(fell), 1)
        self.assertEqual(fell[0]["code"], "IN")
        self.assertEqual(fell[0]["as_of"], "2026-07-23")
        self.assertEqual(fell[0]["age_days"], 90)
        self.assertTrue(fell[0]["source"].startswith("Reserve Bank of India"))

    def test_limit_is_45_days_and_45_is_still_fine(self):
        self.assertEqual(build.FEED_FALLBACK_AFTER_DAYS, 45)
        ok = self.row("IN", (TODAY - timedelta(days=45)).isoformat())
        bad = self.row("IN", (TODAY - timedelta(days=46)).isoformat())
        self.assertEqual(build.fallen_back_rows([ok], TODAY), [])
        self.assertEqual(len(build.fallen_back_rows([bad], TODAY)), 1)

    def test_served_by_its_feed_or_by_hand_or_without_a_feed_is_not_flagged(self):
        rows = [self.row("IN", "2026-07-23", fast=True),            # the feed served
                self.row("IN", "2026-10-21", manual=True),          # a hand entry served
                self.row("JP", "2026-01-01"),                       # no fast source configured
                self.row("US", TODAY.isoformat())]                  # BIS, but current
        self.assertEqual(build.fallen_back_rows(rows, TODAY), [])

    def test_check_stale_fails_on_a_fallen_back_feed_naming_bank_source_and_bis_date(self):
        rows = [self.row("IN", "2026-07-23", name="Reserve Bank of India"), self.row("US", TODAY.isoformat(), fast=True)]
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = build.check_stale(cfg(), TODAY, banks=rows)
            rc_ok = build.check_stale(cfg(), TODAY, banks=[self.row("IN", "2026-10-21", fast=True)])
        self.assertEqual(rc, 1)
        self.assertEqual(rc_ok, 0)
        msg = err.getvalue()
        self.assertIn("FEED DOWN: Reserve Bank of India (IN)", msg)
        self.assertIn("rbi.org.in", msg)
        self.assertIn("2026-07-23", msg)
        self.assertIn("90 days old", msg)
        self.assertIn("fast sources: 1 banks checked", out.getvalue())

    # ---- desk views expire: before the bank's latest decision, after 60 days, or undated ----
    def desk(self, edited, text="No change expected; data-dependent"):
        spec = {"code": "AU", "name": "Reserve Bank of Australia", "next_move": text}
        if edited is not None:
            spec["next_move_edited"] = edited
        return spec

    def test_no_desk_view_never_expires(self):
        self.assertIsNone(build.desk_view_expired({"code": "US", "name": "Fed"}, "2026-09-17", TODAY))

    def test_fresh_desk_view_after_the_latest_decision_stands(self):
        self.assertIsNone(build.desk_view_expired(self.desk(date(2026, 10, 1)), "2026-09-30", TODAY))
        self.assertIsNone(build.desk_view_expired(self.desk("2026-10-01"), None, TODAY))

    def test_desk_view_written_before_the_latest_decision_expires(self):
        r = build.desk_view_expired(self.desk(date(2026, 6, 16)), "2026-09-30", TODAY)
        self.assertIn("before the bank's latest decision on 2026-09-30", r)

    def test_desk_view_over_60_days_old_expires_even_with_no_decision_since(self):
        self.assertEqual(build.DESK_VIEW_MAX_AGE_DAYS, 60)
        self.assertIsNone(build.desk_view_expired(self.desk(TODAY - timedelta(days=60)), "2026-01-01", TODAY))
        r = build.desk_view_expired(self.desk(TODAY - timedelta(days=61)), "2026-01-01", TODAY)
        self.assertIn("61 days ago (limit 60)", r)

    def test_undated_desk_view_expires(self):
        self.assertIn("undated", build.desk_view_expired(self.desk(None), "2026-01-01", TODAY))

    def test_expired_desk_view_is_review_pending_but_not_a_check_stale_failure(self):
        rows = [{"code": "AU", "name": "Reserve Bank of Australia", "as_of": TODAY.isoformat(),
                 "next_move": {"text": "Review pending", "kind": "pending", "edited": "2026-06-16",
                               "was": "No change expected; data-dependent",
                               "reason": "written 2026-06-16, before the bank's latest decision on 2026-09-30"}},
                {"code": "NO", "name": "Norges Bank", "as_of": TODAY.isoformat(),
                 "next_move": {"text": "Steady", "kind": "desk", "edited": TODAY.isoformat()},
                 "override_expired": {"edited": "2026-06-16", "was": "On Hold",
                                      "reason": "written 2026-06-16, before the bank's latest decision on 2026-09-25"}},
                {"code": "US", "name": "Federal Reserve", "as_of": TODAY.isoformat(), "fast": True,
                 "next_move": {"text": "Further hikes likely", "kind": "auto", "edited": ""}}]
        self.assertEqual(build.review_pending(rows), ["AU", "NO"])
        self.assertEqual([e["code"] for e in build.expired_overrides(rows)], ["NO"])
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = build.check_stale(cfg(), TODAY, banks=rows)
        self.assertEqual(rc, 0, "expired hand text is the ops mail's business, not an Action failure")
        self.assertIn("review pending (not a failure; the ops mail reports it): AU, NO", out.getvalue())
        self.assertEqual(err.getvalue(), "")

    # ---- phase overrides expire the same way, and then the rule speaks ----
    def au(self, override_edited):
        spec = {"code": "AU", "name": "Reserve Bank of Australia", "phase_override": "On Hold"}
        if override_edited is not None:
            spec["phase_override_edited"] = override_edited
        return spec

    def test_override_before_the_latest_decision_is_dropped_and_the_rule_says_hiking(self):
        mv = {"date": "2026-09-30", "delta_bps": 25, "direction": "up"}
        phase, source, reason = build.resolve_phase(self.au(date(2026, 6, 16)), mv, TODAY, 6)
        self.assertEqual((phase, source), ("Hiking", "auto"))
        self.assertIn("before the bank's latest decision on 2026-09-30", reason)

    def test_fresh_override_stands(self):
        mv = {"date": "2026-09-30", "delta_bps": 25, "direction": "up"}
        self.assertEqual(build.resolve_phase(self.au(date(2026, 10, 1)), mv, TODAY, 6), ("On Hold", "override", None))

    def test_override_over_60_days_or_undated_is_dropped(self):
        mv = {"date": "2026-01-15", "delta_bps": 25, "direction": "up"}
        self.assertIsNone(build.override_expired(self.au(TODAY - timedelta(days=60)), "2026-01-15", TODAY))
        self.assertIn("61 days ago", build.override_expired(self.au(TODAY - timedelta(days=61)), "2026-01-15", TODAY))
        self.assertIn("undated — no phase_override_edited", build.override_expired(self.au(None), "2026-01-15", TODAY))
        phase, source, _ = build.resolve_phase(self.au(None), mv, TODAY, 6)
        self.assertEqual((phase, source), ("On Hold", "auto"))   # the rule: a hike 9 months ago = On Hold

    def test_no_override_is_just_the_rule(self):
        mv = {"date": "2026-09-30", "delta_bps": 25, "direction": "up"}
        self.assertEqual(build.resolve_phase({"code": "US", "name": "Fed"}, mv, TODAY, 6), ("Hiking", "auto", None))

    def test_the_shipped_config_dates_every_override_and_desk_view(self):
        import yaml
        c = yaml.safe_load(build.CONFIG.read_text())
        for s in c["banks"]:
            if s.get("phase_override"):
                self.assertTrue(s.get("phase_override_edited"), f"{s['code']}: phase_override needs phase_override_edited")
            if s.get("next_move"):
                self.assertTrue(s.get("next_move_edited"), f"{s['code']}: next_move needs next_move_edited")

    def test_the_shipped_config_carries_no_hand_entry_and_india_has_a_fast_source(self):
        import yaml
        c = yaml.safe_load(build.CONFIG.read_text())
        self.assertEqual([s["code"] for s in c["banks"] if s.get("manual_rate")], [],
                         "manual_rate is the emergency fallback; India reads the RBI's own site since 2026-10-21")
        self.assertIn("IN", fs.FAST)
        self.assertTrue(fs.FAST["IN"][0].startswith("Reserve Bank of India"))
        with redirect_stdout(io.StringIO()):
            self.assertEqual(build.check_stale(c, TODAY, banks=[]), 0)


class FeedErrorDates(unittest.TestCase):
    def test_a_feed_that_stays_down_keeps_its_first_date(self):
        got = build.dated_feed_errors([{"code": "AU", "error": "403"}],
                                      [{"code": "AU", "error": "403", "since": "2026-10-30T09:56:57+00:00"}],
                                      "2026-10-30T12:00:00+00:00")
        self.assertEqual(got[0]["since"], "2026-10-30T09:56:57+00:00")

    def test_a_new_failure_or_one_after_a_gap_starts_now(self):
        now = "2026-10-30T12:00:00+00:00"
        self.assertEqual(build.dated_feed_errors([{"code": "NZ", "error": "x"}], [], now)[0]["since"], now)
        self.assertEqual(build.dated_feed_errors([{"code": "NZ", "error": "x"}],
                                                 [{"code": "AU", "since": "2026-10-01T00:00:00+00:00"}], now)[0]["since"], now)


class FeedHiccupKeepsPriorRow(unittest.TestCase):
    """2026-12-08: the RBI page answered 418 and India fell back to BIS's 5.50 of Oct 19."""
    bis = [("2026-10-01", 5.5), ("2026-10-19", 5.5)]
    prior = {"IN": {"code": "IN", "rate": 6.0, "as_of": "2026-12-07", "fast": True}}

    def test_feed_down_keeps_the_newer_prior_feed_row(self):
        self.assertEqual(build.prior_fast_row("IN", None, self.bis, self.prior)["rate"], 6.0)

    def test_feed_answered_uses_this_run(self):
        self.assertIsNone(build.prior_fast_row("IN", {"label": "x"}, self.bis, self.prior))

    def test_prior_row_served_by_bis_or_older_is_not_kept(self):
        bis_row = {"IN": {**self.prior["IN"], "fast": False}}
        self.assertIsNone(build.prior_fast_row("IN", None, self.bis, bis_row))
        old = {"IN": {**self.prior["IN"], "as_of": "2026-10-19"}}
        self.assertIsNone(build.prior_fast_row("IN", None, self.bis, old))


class BisDownStillRefreshesTheRest(unittest.TestCase):
    """2026-12-23: BIS answered 503 for over a day. Every row was carried whole, so the Fed's Kalshi odds
    stood at the last good build's 83% and the page's date read "Data through —"."""
    row = {"code": "US", "rate": 4.125, "as_of": "2026-12-23", "fast": True,
           "path": [{"date": "2023-01-01", "value": 4.375}, {"date": "2026-09-17", "value": 3.875},
                    {"date": "2026-12-10", "value": 4.125}, {"date": "2026-12-23", "value": 4.125}]}

    def test_the_history_comes_back_from_the_published_row(self):
        s = build.prior_series(self.row)
        self.assertEqual(s[-1], ("2026-12-23", 4.125))
        self.assertEqual(build.last_move(s), {"date": "2026-12-10", "delta_bps": 25, "direction": "up"})
        self.assertEqual(build.prior_series(None), [])

    def test_a_build_with_bis_down_has_new_odds_and_a_date(self):
        import json
        import tempfile
        d = Path(tempfile.mkdtemp())
        live = json.loads(build.OUT.read_text())
        for b in live["banks"]:
            b["market"] = {"sources": [{"source": "Kalshi", "p_hike": 0.83}]}
        live["summary"]["as_of"] = live["summary"]["as_of_min"] = None
        (d / "data.json").write_text(json.dumps(live))
        def down(*a, **k):
            raise OSError("HTTP Error 503: Service Unavailable")
        codes = [b["code"] for b in live["banks"]]
        new = {c: {"sources": [{"source": "Kalshi", "p_hike": 0.86}]} for c in codes}
        saved = (build.OUT, build.STATEMENTS, build.fetch_series, build.markets_mod.all_markets,
                 build.diffusion_mod.build_diffusion, build.feeds_mod.all_decisions, build.fast_sources.FAST)
        try:
            build.OUT, build.STATEMENTS = d / "data.json", d / "statements.json"
            build.fetch_series = down
            build.markets_mod.all_markets = lambda today: new
            build.diffusion_mod.build_diffusion = down
            build.feeds_mod.all_decisions = lambda today: {}
            build.fast_sources.FAST = {c: (l, down) for c, (l, _) in build.fast_sources.FAST.items()}
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                build.main()
            out = json.loads((d / "data.json").read_text())
        finally:
            (build.OUT, build.STATEMENTS, build.fetch_series, build.markets_mod.all_markets,
             build.diffusion_mod.build_diffusion, build.feeds_mod.all_decisions, build.fast_sources.FAST) = saved
        self.assertEqual([b["code"] for b in out["banks"]], codes)
        for was, now in zip(live["banks"], out["banks"]):
            self.assertEqual(now["market"]["sources"][0]["p_hike"], 0.86)
            for k in ("rate", "as_of", "as_of_source", "fast", "last_move", "path"):
                self.assertEqual(now[k], was[k], f"{was['code']} {k}")
        self.assertEqual(out["summary"]["as_of"], max(b["as_of"] for b in live["banks"]))
        self.assertEqual(out["summary"]["as_of_min"], min(b["as_of"] for b in live["banks"]))


class CalendarRunwayWaitsForTheNextSchedule(unittest.TestCase):
    """2026-12-08: the RBI's published dates end 2027-02-05 and its next schedule is not out until March."""
    m = {"IN": {"dates": ["2026-12-04", "2027-02-05"], "next_schedule_due": "2027-03-31"},
         "GB": {"dates": ["2026-12-17", "2027-02-04"]}}

    def test_not_flagged_before_the_schedule_is_due(self):
        self.assertEqual([e["code"] for e in build.calendar_running_out(self.m, date(2026, 12, 8))], ["GB"])

    def test_flagged_again_once_the_due_date_passes(self):
        codes = [e["code"] for e in build.calendar_running_out(self.m, date(2027, 3, 31))]
        self.assertIn("IN", codes)

    def test_the_real_file_loads_the_field(self):
        self.assertEqual(build.load_meetings()["IN"]["next_schedule_due"], "2027-03-31")


class PolicyTable(unittest.TestCase):
    """data/policy_rates.json, the one table the home and International pages read."""
    ROW = {"code": "XM", "name": "European Central Bank", "country": "Euro area", "rate": 2.5,
           "rate_display": "2.50%", "as_of": "2026-12-21", "as_of_source": "ECB", "manual": False,
           "last_move": {"date": "2026-09-16", "delta_bps": 25},
           "pending_move": {"rate": 2.75, "effective": "2026-12-23", "rate_display": "2.75%"}}

    def test_rate_in_force_and_the_decided_move(self):
        r = build.policy_table([self.ROW], {}, "t")["rates"]["Euro area"]
        self.assertEqual((r["rate"], r["pending"]), (2.5, {"rate": 2.75, "effective": "2026-12-23"}))

    def test_the_fed_is_a_range(self):
        us = dict(self.ROW, code="US", country="United States", rate=4.125, pending_move=None)
        r = build.policy_table([us], {}, "t")["rates"]["United States"]
        self.assertEqual((r["lower"], r["upper"], r["pending"]), (4.0, 4.25, None))

    def test_brazil_survives_either_source_failing(self):
        def down(*a):
            raise OSError("503")
        keep = build.fetch_series, build.RATES, dict(build.fast_sources.TABLE_ONLY)
        try:
            build.fetch_series = down
            build.fast_sources.TABLE_ONLY["BR"] = ("BCB", lambda s: [("2026-11-01", 14.0), ("2026-12-10", 13.75)])
            r = build.table_only_rates()["Brazil"]
            self.assertEqual((r["rate"], r["as_of"], r["move_bps"]), (13.75, "2026-12-10", -25))
            import tempfile
            build.RATES = Path(tempfile.mkdtemp()) / "r.json"
            build.RATES.write_text(json.dumps({"rates": {"Brazil": r}}))
            build.fast_sources.TABLE_ONLY["BR"] = ("BCB", down)
            self.assertEqual(build.table_only_rates()["Brazil"], r)
        finally:
            build.fetch_series, build.RATES = keep[:2]
            build.fast_sources.TABLE_ONLY.update(keep[2])


class DecisionTopUp(unittest.TestCase):
    """The Bank of Canada's Valet feed lagged its 2026-12-09 hike (2.50 printed for the day,
    nothing after for two days) while the page showed the bank's own "raises … to 2¾%"."""
    HIKE = {"announced": "2026-12-09",
            "title": "Bank of Canada raises the policy rate by 25 basis points to 2\u00be%"}

    def test_headline_rates(self):
        self.assertEqual(build.decision_rate(self.HIKE["title"]), 2.75)
        self.assertEqual(build.decision_rate("Bank of Canada lowers policy rate to 2.25%"), 2.25)
        self.assertIsNone(build.decision_rate("Bank of Canada maintains policy rate at 2\u00bc%"))

    def test_announced_rate_replaces_the_stale_same_day_print(self):
        s, ann = build.apply_decision("CA", [("2026-12-08", 2.5), ("2026-12-09", 2.5)], self.HIKE)
        self.assertEqual(ann, "2026-12-09")
        self.assertEqual(s, [("2026-12-08", 2.5), ("2026-12-09", 2.75)])

    def test_feed_that_caught_up_wins(self):
        s, ann = build.apply_decision("CA", [("2026-12-10", 2.75)], self.HIKE)
        self.assertIsNone(ann)
        self.assertEqual(s, [("2026-12-10", 2.75)])

    def test_only_listed_banks(self):
        self.assertIsNone(build.apply_decision("IN", [("2026-12-09", 2.5)], self.HIKE)[1])

    def test_every_lagging_bank_moves_on_its_own_words(self):
        """The banks' own 2026 headlines and opening lines (the SNB's from its last move, June 2025):
        a source still a decision behind never keeps the old rate on a page."""
        rba = "Statement by the Monetary Policy Board: Monetary Policy Decision"
        cases = [
            ("GB", 3.75, 4.0, "Bank rate increased to 4% - November 2026 Monetary Policy Summary and Minutes", ""),
            ("NO", 4.25, 4.5, "Policy rate raised to 4.50%", ""),
            ("SE", 1.75, 2.0, "Policy rate raised to 2 per cent", ""),
            ("AU", 4.6, 4.85, rba, "At its meeting today, the Board decided to increase the cash rate target by "
                                   "25 basis points to 4.85 per cent. Inflation remains elevated"),
            ("CH", 0.25, 0.0, "x", "Swiss National Bank eases monetary policy and lowers SNB policy rate to 0% The "
                                   "SNB is lowering the SNB policy rate by 0.25 percentage points to 0%."),
            ("CH", 0.0, -0.25, "x", "The SNB is lowering the SNB policy rate by 0.25 percentage points to \u22120.25%."),
            ("CN", 3.0, 2.9, "x", "as follows: the one-year LPR is 2.9% and the over-five-year LPR is 3.4%."),
        ]
        for code, old, new, title, excerpt in cases:
            s, ann = build.apply_decision(code, [("2026-11-01", old)],
                                          {"announced": "2026-11-05", "title": title, "excerpt": excerpt})
            self.assertEqual((code, s[-1], ann), (code, ("2026-11-05", new), "2026-11-05"))
        holds = [
            ("GB", 4.0, "Bank Rate maintained at 4% - December 2026 Monetary Policy Summary and Minutes",
             "voted by a majority of 5-4 to maintain Bank Rate at 4%. Four members voted to increase Bank Rate by "
             "0.25 percentage points, to 4.25%."),
            ("AU", 4.85, rba, "the Board decided to leave the cash rate target unchanged at 4.85 per cent."),
            ("NO", 4.5, "Policy rate kept unchanged at 4.5%", ""),
            ("CH", 0.0, "x", "Swiss National Bank leaves SNB policy rate unchanged at 0%. The discount is unchanged at "
                             "0.25 percentage points."),
            ("CN", 3.0, "x", "the one-year LPR is 3.0% and the over-five-year LPR is 3.5%."),
        ]
        for code, rate, title, excerpt in holds:
            self.assertIsNone(build.apply_decision(code, [("2026-11-01", rate)], {
                "announced": "2026-12-17", "title": title, "excerpt": excerpt})[1], code)

    def test_rbnz_past_tense_headline_tops_up_lagging_bis(self):
        """BIS read 2.75 through Dec 4 beside the RBNZ's own Dec 9 "OCR increased … to 3%"."""
        dec = {"announced": "2026-12-09", "title": "OCR increased by 25 basis points to 3%"}
        self.assertEqual(build.decision_rate(dec["title"]), 3.0)
        self.assertIsNone(build.decision_rate("OCR held at 2.75%"))
        self.assertEqual(build.decision_rate("Policy rate raised to 2 per cent"), 2.0)
        self.assertIsNone(build.decision_rate("Policy rate kept unchanged at 4.5 percent"))
        s, ann = build.apply_decision("NZ", [("2026-12-03", 2.75), ("2026-12-04", 2.75)], dec)
        self.assertEqual(ann, "2026-12-09")
        self.assertEqual(s[-1], ("2026-12-09", 3.0))

    def test_boj_rate_read_from_the_statement_body(self):
        """BIS read 1.25 through Dec 15 beside the BoJ's own Dec 18 move to "around 1.5 percent"."""
        dec = {"announced": "2026-12-18", "title": "Change in the Guideline for Money Market Operations",
               "excerpt": ("December 18, 2026\nBank of Japan\n[Note]\nThe Bank will encourage the "
                           "uncollateralized overnight call rate to remain at around 1.5\npercent.\n"
                           "The interest rate applied to the complementary deposit facility ... will be "
                           "1.5 percent.\nThe basic loan rate ... will be 1.75\npercent.")}
        self.assertEqual(build.guideline_rate(dec["excerpt"]), 1.5)
        s, ann = build.apply_decision("JP", [("2026-09-24", 1.25), ("2026-12-15", 1.25)], dec)
        self.assertEqual(ann, "2026-12-18")
        self.assertEqual(s[-1], ("2026-12-18", 1.5))
        hold = {"announced": "2026-10-30", "title": "Statement on Monetary Policy",
                "excerpt": "The Bank will encourage the uncollateralized overnight call rate to remain at around 1.25 percent."}
        self.assertIsNone(build.apply_decision("JP", [("2026-10-29", 1.25)], hold)[1])
        self.assertIsNone(build.apply_decision("JP", [("2026-12-15", 1.25)], {"announced": "2026-12-18", "title": "x"})[1])

    def test_feed_refused_this_run_uses_the_prior_decision(self):
        prior = {"NZ": {"decision": {"announced": "2026-12-09",
                                     "title": "OCR increased by 25 basis points to 3%"}}}
        dec = build.decision_for_rate("NZ", {"NZ": {"error": "HTTPError: HTTP Error 403"}}, prior)
        self.assertEqual(dec["announced"], "2026-12-09")
        fresh = {"NZ": {"announced": "2026-12-10", "title": "x"}}
        self.assertEqual(build.decision_for_rate("NZ", fresh, prior)["announced"], "2026-12-10")
        self.assertEqual(build.decision_for_rate("NZ", {}, {}), {})

    def test_ecb_decided_move_not_yet_in_force(self):
        text = ("The Governing Council decided to raise the three key ECB interest rates by 25 basis points. "
                "Accordingly, the interest rates on the deposit facility, the main refinancing operations and the "
                "marginal lending facility will be increased to 2.75%, 2.90% and 3.15% respectively, with effect "
                "from 23 December 2026.")
        day = build.date
        got = build.pending_move("XM", text, 2.5, day(2026, 12, 22))
        self.assertEqual((got["rate"], got["rate_display"], got["delta_bps"], got["direction"], got["effective"]),
                         (2.75, "2.75%", 25, "up", "2026-12-23"))
        self.assertIsNone(build.pending_move("XM", text, 2.75, day(2026, 12, 23)))    # in force
        self.assertIsNone(build.pending_move("GB", text, 2.5, day(2026, 12, 22)))
        hold = ("The interest rates on the deposit facility, the main refinancing operations and the marginal "
                "lending facility will remain unchanged at 2.50%, 2.65% and 2.90% respectively.")
        self.assertIsNone(build.pending_move("XM", hold, 2.5, day(2026, 10, 30)))


class BisServiceDown(unittest.TestCase):
    """2026-12-23 to 12-25: the BIS data service answered 503, so the Bank of Japan's row kept its
    announcement day while the BIS's bulk file, on another server, already had the change."""
    ROWS = ("STRUCTURE,FREQ:Frequency,REF_AREA:Reference area,TIME_PERIOD:Time period or range,OBS_VALUE:Observation Value\n"
            "dataflow,D: Daily,JP: Japan,2026-12-21,1.5\n"
            "dataflow,D: Daily,JP: Japan,2026-12-18,1.25\n"
            "dataflow,D: Daily,JP: Japan,2026-12-20,NaN\n"
            "dataflow,D: Daily,JP: Japan,2014-12-31,0.1\n"
            "dataflow,M: Monthly,JP: Japan,2026-11,1.25\n"
            "dataflow,D: Daily,US: United States,2026-12-21,4.125\n")

    def run_with(self, bulk_ok):
        import io, zipfile
        from unittest import mock
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("WS_CBPOL_csv_flat.csv", self.ROWS)

        def opened(req, timeout=None):
            if "bulk" in req.full_url and bulk_ok:
                return io.BytesIO(buf.getvalue())
            raise OSError("HTTP Error 503")
        build.bulk_rates.cache_clear()
        self.addCleanup(build.bulk_rates.cache_clear)
        with mock.patch.object(build.urllib.request, "urlopen", opened):
            return build.fetch_series("JP")

    def test_the_bulk_file_stands_in(self):
        self.assertEqual(self.run_with(True), [("2026-12-18", 1.25), ("2026-12-21", 1.5)])

    def test_both_down_still_raises_so_the_prior_row_is_carried(self):
        with self.assertRaises(OSError):
            self.run_with(False)


class YearToDate(unittest.TestCase):
    """The year-to-date change belongs to the year of the reading, not of the run (2027-01-01)."""
    BOC = [("2025-10-30", 2.25), ("2026-09-10", 2.5), ("2026-12-10", 2.75), ("2026-12-30", 2.75)]

    def test_a_december_reading_keeps_that_years_change(self):
        self.assertEqual(build.ytd_change(self.BOC), 50)

    def test_the_count_resets_with_the_first_reading_of_the_new_year(self):
        self.assertEqual(build.ytd_change(self.BOC + [("2027-01-04", 2.75)]), 0)

    def test_no_reading_before_the_year_is_no_number(self):
        self.assertIsNone(build.ytd_change([("2026-12-16", 1.5)]))


if __name__ == "__main__":
    unittest.main(verbosity=1)
