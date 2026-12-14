"""Validate the three checked-in candidates independently of the exporter."""
import csv
import json
import sys
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import export_ai_data as export


def load(name):
    return json.loads((ROOT / name).read_text(encoding="utf-8-sig"))


class Prototype(unittest.TestCase):
    def test_source_parity(self):
        a, b = load("prices.json"), load("pool_scores.json")
        c, d = load("tdcc_data.json"), load("research_theses.json")
        with (ROOT / "history_data.csv").open(encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        generated = {doc["code"]: doc for doc in export.build()}
        self.assertEqual(set(generated), {"2330", "2303", "6213"})
        for code in generated:
            with self.subTest(code=code):
                doc = load(f"ai_data/{code}.json")
                self.assertEqual(doc, generated[code])
                self.assertEqual(set(doc), {"code", "A", "B", "C", "D", "daily"})
                self.assertRegex(doc["code"], r"^[0-9]{4}$")
                price, = [x for x in a["prices"] if x["id"] == code]
                score, = [x for x in b["scores"] if x["code"] == code]
                bars = [{"date": r["date"], **{key: float(r[key]) for key in
                         ("open", "high", "low", "close", "volume")}}
                        for r in rows if r["code"] == code]
                expected = {
                    "A": ("prices.json", a["updated"], price),
                    "B": ("pool_scores.json", score["updated"], score),
                    "C": ("tdcc_data.json", c["last_updated"], c["data"][code]),
                    "D": ("research_theses.json", d["last_updated"], d["theses"].get(code)),
                    "daily": ("history_data.csv", None, bars),
                }
                for key, (source, updated, raw) in expected.items():
                    block = doc[key]
                    self.assertEqual((block["source"], block["updated"]), (source, updated))
                    self.assertEqual(json.dumps(block["data"], sort_keys=True, allow_nan=False),
                                     json.dumps(raw, sort_keys=True, allow_nan=False))
                    self.assertIsInstance(block["missing"], list)
                    for field, value in block.items():
                        if value is None:
                            self.assertIn(field, block["missing"])
                self.assertEqual(doc["B"]["price_basis"], b["price_basis"])
                self.assertEqual(doc["B"]["ma60"], score["metrics"].get("ma60"))
                self.assertEqual(doc["B"]["trading_date"], bars[-1]["date"])
                self.assertEqual(doc["daily"]["trading_date"], bars[-1]["date"])
                self.assertEqual(score["price"], bars[-1]["close"])
                self.assertEqual(score["volume"], round(bars[-1]["volume"]))
                for key in ("A", "C", "D"):
                    self.assertIsNone(doc[key]["trading_date"])
                weekly = doc["C"]["data"]["history"]
                self.assertEqual(doc["C"]["observation_date"], weekly[-1]["date"])
                for series, fmt in ((bars, "%Y-%m-%d"), (weekly, "%Y%m%d")):
                    dates = [datetime.strptime(x["date"], fmt) for x in series]
                    self.assertEqual(dates, sorted(set(dates)))
                    self.assertGreater(len(dates), 1)
                self.assertIsNone(doc["D"]["event_verified"])
                self.assertIsNone(doc["D"]["confirmed_valuation"])
                if code == "6213":
                    self.assertIsNone(doc["D"]["data"])

    def test_private_fields(self):
        for field in ("cash", "cost", "quantity", "api_key", "credentials"):
            with self.assertRaises(ValueError):
                export.check_public({"history": [{field: 1}]})
        with self.assertRaises(ValueError):
            export.check_public({"note": "API_KEY=example"})

    def test_string_id_and_missing(self):
        row = {"id": "0050", "price": None}
        self.assertEqual(export.one([row], "id", "0050"), row)
        self.assertIsNone(export.one([row], "id", "50"))
        self.assertIn("data.price", export.module("prices.json", None, None, row)["missing"])


if __name__ == "__main__":
    unittest.main()
