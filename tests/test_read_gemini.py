"""Synthetic transport and module data only. No live requests."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from datetime import date

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import read_gemini as r
from read_gemini import p

encode = p.ai.encode


class Reader(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.files = {}
        self.ref = {"ref": p.REF, "object": {"type": "commit", "sha": r.ACCEPTED}}
        self.q = dict(snapshot_type="historical_only", freshness="unknown", market_date=None,
                      as_of="2026-12-14", limitations="historical", source_commit="a"*40,
                      counts=dict(PASS=0, PARTIAL=12, BLOCK=0), stocks={},
                      unsupported={"0050": dict(type="ETF", reason="no_approved_source")})
        for code in p.CODES:
            doc = {k: dict(data=None, missing=["data"], updated=None, trading_date=None)
                   for k in r.MODULES}
            doc["code"] = code
            doc["C"]["observation_date"] = None
            doc["D"].update(confirmed_valuation=None, forecast_as_of=None)
            doc["A"].update(data=dict(id=code, price=1, reference=None, is_realtime=True),
                            updated="2026-12-14 15:01", missing=["trading_date"])
            self.files[code + ".json"] = raw = encode(doc)
            self.q["stocks"][code] = dict(p.ai.quality(doc, date(2026, 12, 14)),
                                           sha256=p.digest(raw), gate="PARTIAL", quote_trading_date=None)
        self.files["quality.json"] = encode(self.q)
        pin = patch.object(r, "QUALITY_SHA", p.digest(self.files["quality.json"]))
        pin.start()
        self.addCleanup(pin.stop)

    def get(self, url):
        self.calls.append(url)
        if url == r.REF_URL:
            raw = encode(self.ref)
            self.ref["object"]["sha"] = "b"*40  # concurrent publication
            return raw
        self.assertIn("/" + r.ACCEPTED + "/ai_data/", url)
        return self.files[url.split("/")[-1]]

    def test_single_resolution_and_order(self):
        j = r.read(["2330", "2317", "2330"], self.get)
        self.assertEqual(j["release"], r.ACCEPTED)
        self.assertEqual([x.split("/")[-1] for x in self.calls],
                         ["gemini-pilot", "quality.json", "2330.json", "2317.json"])

    def test_no_realtime_or_imputation(self):
        result = r.read(["2330"], self.get)
        self.assertFalse(result["realtime_allowed"])
        one = result["stocks"]["2330"]
        self.assertNotIn("is_realtime", one["modules"]["A"]["data"])
        self.assertIsNone(one["modules"]["A"]["data"]["reference"])
        self.assertEqual(one["use"]["B"], "missing")
        self.assertIsNone(one["modules"]["B"]["data"])

    def test_earlier_assessment(self):
        data = r.read(["2330"], self.get, today=date(2026, 12, 15))
        self.assertEqual(data["as_of"], "2026-12-14")
        self.assertEqual(data["executed_on"], "2026-12-15")
        self.assertNotIn(False, data["stocks"]["2330"]["current_stale"].values())

    def test_unsupported(self):
        self.assertFalse(r.read(["0050"], self.get)["stocks"])
        self.assertEqual(len(self.calls), 2)

    def test_bad_code(self):
        for code in (50, "500", "../2330"):
            with self.assertRaises(ValueError):
                r.read([code], self.get)
        self.assertFalse(self.calls)

    def test_unaccepted_head(self):
        self.ref["object"]["sha"] = "c"*40
        with self.assertRaises(ValueError):
            r.read(["2330"], self.get)
        self.assertEqual(len(self.calls), 1)

    def test_quality_tampering(self):
        self.files["quality.json"] += b" "
        with self.assertRaises(ValueError):
            r.read(["2330"], self.get)
        self.assertEqual(len(self.calls), 2)

    def test_different_batch(self):
        self.files["2317.json"] = self.files["2330.json"]
        with self.assertRaises(ValueError):
            r.read(["2330", "2317"], self.get)

    def test_even_pinned_block_fails(self):
        self.q["stocks"]["2330"]["gate"] = "BLOCK"
        self.files["quality.json"] = raw = encode(self.q)
        with patch.object(r, "QUALITY_SHA", p.digest(raw)), self.assertRaises(ValueError):
            r.read(["2330"], self.get)
        self.assertEqual(len(self.calls), 2)

    def test_policy(self):
        q = dict(available=r.MODULES, stale=dict.fromkeys(r.MODULES, None),
                 flags=["B_unaligned", "insufficient_history"])
        q["stale"]["C"] = True
        self.assertEqual(r.policy(q), dict(A="history_only", daily="limited_history_only",
                                         B="blocked", C="stale_history_only", D="research_only"))

    def test_timeout(self):
        with self.assertRaises(TimeoutError):
            r.read(["2330"], lambda _: (_ for _ in ()).throw(TimeoutError()))


if __name__ == "__main__":
    unittest.main()
