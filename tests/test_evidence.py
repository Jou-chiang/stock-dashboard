"""Strategy boundaries, with synthetic data and no external I/O."""
from datetime import date, timedelta
import unittest
import json
import tempfile
from pathlib import Path
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

import generate_snapshot as snapshot
from generate_snapshot import combined_exposure
from price_adapter import PriceSeries
from screener_v2 import evaluate, validate_maturity


def bars(closes):
    return [dict(date=(date(2026, 1, 1)+timedelta(days=i)).isoformat(),
                 close=p, open=p, high=p+1, low=p-1, volume=2000)
            for i, p in enumerate(closes)]


class Maturity(unittest.TestCase):
    def setUp(self):
        self.rows = bars([100]*60 + [101, 102, 101, 101, 100.5, 90] + [90]*5)
        for r, volume in zip(self.rows[60:], (4000, 4000, 2100)):
            r["volume"] = volume

    def step(self, n, prev=None, *, fresh=True, flows=True):
        rows = self.rows[:n]
        day = rows[-1]["date"]
        inst = [dict(date=r["date"], name=name, buy=400000, sell=0)
                for r in rows[-6:] for name in ("Investment_Trust", "Foreign_Investor")]
        result = evaluate(rows, inst if flows else inst[:-1], previous=prev,
                          session_date=day if fresh else rows[-2]["date"])
        result.update(score_version=3,
                      vol_ratio=rows[-1]["volume"]*5/sum(r["volume"] for r in rows[-6:-1]),
                      risk_checks=dict(blacklisted=result["excluded"], low_volume=False, ma_divergence=False))
        validate_maturity(result)
        return result

    def test_episode_and_same_day_replay(self):
        prev = self.step(60)
        for n, stage, reason in [(61, "confirmed", "trigger"), (62, "candidate", "follow_through"),
                                 (63, "confirmed", "price_risk"), (64, "watch", "support_lost"),
                                 (65, "watch", "support_lost"), (66, None, "breakout_lost")]:
            row = self.step(n, prev)
            trace = row["maturity"]["breakout"]
            self.assertEqual((trace["stage"], trace["changes"][-1][2]), (stage, reason))
            self.assertEqual(trace["changes"][0][0], self.rows[60]["date"])
            self.assertEqual(row, self.step(n, row))
            if n == 65:
                self.assertEqual(trace, prev["maturity"]["breakout"])
            prev = row
        for n in range(67, 72):
            prev = self.step(n, prev)
        self.assertNotIn("breakout", prev["maturity"])

    def test_multiple_setups_do_not_rescore(self):
        first = self.step(61)
        self.assertEqual(first["maturity"]["breakout"]["changes"][0][2], "baseline")
        row = self.step(62, first)
        self.assertEqual(row["maturity"]["launch"]["stage"], "watch")
        self.assertEqual(row["maturity"]["breakout"]["stage"], "candidate")
        single = self.step(62)
        self.assertNotEqual(single["maturity"], row["maturity"])
        for key in ("score", "criteria", "risk", "risk_score", "strategy", "excluded"):
            self.assertEqual(row[key], single[key])
        for bad in (dict(excluded=True), dict(session_date=None), dict(risk="high"), dict(risk_checks={})):
            with self.assertRaises(ValueError):
                validate_maturity(dict(row, **bad))

    def test_gap_rollback_stale_and_missing(self):
        prev = self.step(61)
        for opts in (dict(fresh=False), dict(flows=False)):
            row = self.step(62, prev, **opts)
            self.assertTrue(all(t["stage"] != "candidate" for t in row["maturity"].values()))
        gap = self.step(62, self.step(60))["maturity"]["breakout"]
        self.assertEqual(gap["changes"][0][2], "gap")
        self.assertEqual(gap["stage"], "confirmed")
        with self.assertRaises(ValueError):
            self.step(60, prev)
        self.assertFalse(self.step(40)["maturity"])


class Evidence(unittest.TestCase):
    def test_cross_can_precede_watch_but_not_cancel_exclusion(self):
        rows = bars([110]*45 + list(range(109, 95, -1)) + [97, 98, 99])
        result = evaluate(rows, [])
        self.assertEqual(result["strategy"], "reversal")
        self.assertEqual(result["maturity"]["reversal"]["stage"], "watch")
        self.assertTrue(result["excluded"])
        self.assertEqual((result["score"], result["risk"]), (0, "high"))
        self.assertEqual(result["criteria"]["s4"], 0)

    def test_no_full_s5_on_drawdown_or_chase(self):
        for closes in ([100]*60+[85], [120]*45+[90]*19+[95], [100]*60+[120]):
            result = evaluate(bars(closes), [])
            self.assertEqual(result["criteria"]["s5"], 0)
            self.assertNotEqual(result["risk"], "low")
        self.assertIsNone(evaluate(bars([100]*20), [])["metrics"]["ret20"])

    def test_institutional_gap_not_zero_or_a_bear_override(self):
        rows = bars([100]*60+[82])
        flows = [dict(name=n, date=r["date"], buy=500000, sell=0)
                 for r in rows[-6:] for n in ("Investment_Trust", "Foreign_Investor")]
        score = evaluate(rows, flows)
        self.assertEqual(score["criteria"]["s1"], 1)
        self.assertTrue(score["excluded"])
        del flows[-3]
        self.assertIsNone(evaluate(rows, flows)["criteria"]["s1"])

    @patch.object(snapshot, "fetch_finmind", return_value=[])
    def test_each_close_uses_its_own_60_day_mean(self, _):
        rows = bars([150]*9+[100]*50+[101]+[95]*9)
        def signals(rows, strategy):
            series = PriceSeries("TEST", rows, "adjusted", [], {})
            return snapshot.compute_stock_signals(dict(code="TEST", type=strategy, cost=120),
                                                  series, None, None, {}, {})[0]
        core = signals(rows, "CORE")
        self.assertTrue(core["core_deep_drawdown"])
        self.assertIsNone(signals(rows[1:], "CORE")["core_deep_drawdown"])
        self.assertIsNone(core["short_cost_stop_hit"])
        self.assertTrue(signals(rows, "SHORT")["short_cost_stop_hit"])
        rows[-2]["volume"] = None
        self.assertIsNone(signals(rows, "SWING")["ma20_break_confirmed"])
        self.assertIsNone(signals(rows, "SHORT")["short_momentum"])

    @patch.object(snapshot, "fetch_finmind")
    def test_retail_people_not_whale_count(self, fetch):
        today = date.today()
        fetch.return_value = [dict(date=(today-timedelta(days=i)).isoformat(), buy=100, sell=0)
                              for i in range(5)]
        prev = dict(date=(today-timedelta(days=7)).isoformat(), retail_pct=4, retail_people=100, over1000_pct=60)
        last = dict(date=today.isoformat(), retail_pct=4, retail_people=99, over1000_pct=61, over1000_people_chg=1)
        def diagnosis():
            data = {"TEST": dict(latest=last, history=[prev, last])}
            return snapshot.compute_chip_diagnosis("TEST", data, False, today.isoformat())[0]
        self.assertEqual(diagnosis(), "improving")
        last["retail_people"] = 101
        self.assertEqual(diagnosis(), "divergent_dir")
        del last["retail_people"]
        self.assertIsNone(diagnosis())

    @patch.object(snapshot, "fetch_finmind", return_value=[])
    def test_unknown_is_not_neutral(self, _):
        market, extreme = snapshot.compute_market_regime()
        self.assertEqual(market["regime"], "unknown")
        self.assertIsNone(extreme)
        self.assertIsNone(market["day_change_pct"])
        item = dict(status="verified", verified_at=date.today().isoformat(), method="PE",
                    consensus_forecast={"2026_eps_range": [5, 6], "target_pe_range": [20, 30]})
        status, event, ceiling, _ = snapshot.evaluate_thesis("TEST", {"theses":{"TEST":item}})
        self.assertNotEqual(status, "verified")
        self.assertIsNone(ceiling)
        self.assertIsNone(event)

    def test_same_symbol_is_one_exposure(self):
        lots = [("A", 10, 10), ("A", 12, 10), ("A", 6, 10), ("B", 50, 10)]
        weights, total = combined_exposure(lots, 220)
        self.assertEqual(total, 1000)
        self.assertEqual(weights["A"], 28)
        self.assertEqual(combined_exposure(lots, None), ({}, None))
        self.assertEqual(combined_exposure(lots+[("C", 2, None)], 220), ({}, None))

    @patch.object(snapshot, "fetch_finmind", return_value=[])
    def test_combined_limit_in_snapshot(self, _):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            book = dict(cash=7400, cash_status="ok",
                        holdings=[dict(code="TEST", qty=q, cost=120, type=strategy)
                                  for q, strategy in [(10, "CORE"), (10, "SWING"), (6, "SHORT")]])
            source, target = path/"book.json", path/"result.json"
            source.write_text(json.dumps(book))
            series = PriceSeries("TEST", bars([100]*70), "adjusted", [], {})
            with patch.multiple(snapshot, BASE_DIR=path, PORTFOLIO_FILE=source,
                                SNAPSHOT_FILE=target, THESES_FILE=path/"unused", TDCC_FILE=path/"unused"), \
                    patch.object(snapshot, "load_price_adapter", return_value=series), \
                    patch.dict(snapshot.os.environ, SKIP_GEN_ADJ="1"), redirect_stdout(StringIO()):
                snapshot.generate_snapshot()
            result = json.loads(target.read_text())
            self.assertEqual([h["combined_weight_pct"] for h in result["holdings"]], [26]*3)
            warnings = result["portfolio_risk"]["violations"]
            self.assertEqual(sum("單檔超標" in w for w in warnings), 1)
