from datetime import date
import unittest
from unittest.mock import patch
import release_state as s
from release_state import p


def fixture(day, price=1, fresh_source=False):
    data = {}
    stocks = {}
    for code in p.CODES:
        doc = {k: dict(data=None, missing=["data"], updated=None, trading_date=None)
               for k in s.reader.MODULES}
        doc["code"] = code
        doc["C"]["observation_date"] = None
        doc["D"].update(confirmed_valuation=None, forecast_as_of=None, event_verified=None)
        doc["B"].update(ma60=None, date_basis=None)
        doc["A"].update(data=dict(id=code, price=price), updated="2026-12-14 15:0" + str(price))
        stocks[code] = p.inspect(doc, doc, day)
        data[code] = p.ai.encode(doc)
    data["quality"] = p.ai.encode(dict(as_of=day.isoformat(), generated_date=day.isoformat(),
        market_date=None, snapshot_type="historical_only", freshness="unknown",
        counts={"PARTIAL": 12, "BLOCK": 0, "PASS": 0}, stocks=stocks, limitations="history",
        source_commit="new" if fresh_source else s.INITIAL.source,
        previous_release=s.INITIAL.release if day.day > 14 else p.PREVIOUS,
        unsupported={"0050": {"type": "ETF", "reason": "no_approved_source"}}))
    return data


class State(unittest.TestCase):
    def setUp(self):
        self.old = fixture(date(2026, 12, 14))
        anchor = s.Record(s.INITIAL.release, p.digest(self.old["quality"]), s.INITIAL.source)
        pin = patch.object(s, "INITIAL", anchor)
        pin.start()
        self.addCleanup(pin.stop)
        self.ev = dict(replay=True, output=anchor.source, evidence_matched=True)
        self.new = fixture(date(2026, 12, 15))

    def test_clock_only(self):
        self.assertEqual(s.compare(self.old, self.new, self.ev, s.INITIAL.release), ("NO CHANGE", []))

    def test_changed(self):
        ev = dict(replay=False, output="new", base=s.INITIAL.source, evidence_matched=True)
        new = fixture(date(2026, 12, 15), 2, True)
        self.assertEqual(s.compare(self.old, new, ev, s.INITIAL.release)[0], "NEEDS_APPROVAL")
        with self.assertRaises(ValueError):
            s.compare(self.old, new, ev | dict(base="rollback"), s.INITIAL.release)

    def test_conflict(self):
        with self.assertRaises(ValueError):
            s.compare(self.old, self.new, self.ev, "competitor")

    def test_tamper(self):
        for key in ("quality", "2330"):
            with self.assertRaises(ValueError):
                s.compare(self.old | {key: b"{}"}, self.new, self.ev, s.INITIAL.release)

    def test_rotation_proof_only(self):
        expected = fixture(date(2026, 12, 15), 2, True)
        anchor = s.INITIAL
        successor = s.Record("next", p.digest(expected["quality"]), "new")
        with patch.object(s, "baseline_bytes_for_rotation", return_value=self.old), patch.object(
                s, "readback", return_value=expected), patch.object(s.remote, "api", return_value={
                    "sha": "new", "parents": [{"sha": anchor.source}]}), patch.object(
                        s, "head", side_effect=["next", "competitor"]):
            self.assertFalse(s.verify_rotation(successor, expected)["trust_updated"])
            self.assertIs(s.INITIAL, anchor)
            with self.assertRaisesRegex(ValueError, "rotation conflict"):
                s.verify_rotation(successor, expected)

    def test_no_trust_write(self):
        with self.assertRaises(ValueError):
            s.verify_rotation(s.INITIAL, self.old)
        with patch.object(s, "baseline_bytes_for_rotation", return_value=self.old), patch.object(
                s, "readback", side_effect=TimeoutError()), self.assertRaises(TimeoutError):
            s.verify_rotation(s.Record("next", p.digest(self.new["quality"]), "new"), self.new)
