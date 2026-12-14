"""Validate the three checked-in candidates independently of the exporter."""
import csv
import json
import sys
import unittest
import tempfile
import shutil
from datetime import date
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
                doc = generated[code]
                self.assertEqual(doc, export.approved(code))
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
                    "D": ("research_theses.json", d["last_updated"], export.approved(code)["D"]["data"]),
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

    def test_string_id_and_missing(self):
        row = {"id": "0050", "price": None}
        self.assertEqual(export.one([row], "id", "0050"), row)
        self.assertIsNone(export.one([row], "id", "50"))
        self.assertIn("data.price", export.module("prices.json", None, None, row)["missing"])


class SafeExport(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ("prices.json", "pool_scores.json", "history_data.csv",
                     "tdcc_data.json", "research_theses.json"):
            shutil.copyfile(ROOT / name, self.root / name)
        self.output = self.root / ".ai_export"
        self.public = self.output / "public"

    def write(self, name, data):
        (self.root / name).write_bytes(export.encode(data))

    def read(self, code):
        return json.loads((self.public / (code + ".json")).read_bytes())

    def test_exact_bytes_and_repeat(self):
        snapshots = []
        for _ in range(2):
            export.export_safe(self.root, date(2026, 12, 14))
            snapshots.append((self.output / "quality.json").read_bytes())
            self.assertEqual(sorted(p.name for p in self.public.iterdir()),
                             ["2303.json", "2330.json", "6213.json"])
            for code, (fixture, _) in export.APPROVED.items():
                self.assertEqual((self.public / (code + ".json")).read_bytes(),
                                 (ROOT / "ai_data" / fixture).read_bytes())
        self.assertEqual(*snapshots)
        self.assertFalse((self.root / "ai_data").exists())

    def test_research(self):
        export.export_safe(self.root)
        for code in ("2330", "2303"):
            original = load("research_theses.json")["theses"][code]
            block = self.read(code)["D"]
            data = block["data"]
            self.assertEqual(data["consensus_forecast"], original["consensus_forecast"])
            self.assertEqual(data["status"], "draft")
            self.assertEqual(data["consensus_forecast"]["verification_status"], "unverified")
            self.assertFalse(set(block["missing"]) & set(block["redacted"]))
            self.assertEqual(len(block["redacted"]), 6 if code == "2330" else 7)
            self.assertIsNone(data["last_report_note"])
            self.assertTrue(all(v is None for v in data["thesis_points"].values()))
            self.assertTrue(all(v is None for v in data["catalysts"]))
            for row in data["broker_reports"]:
                for key in ("broker", "rating", "target_price"):
                    self.assertIsNone(row[key])
            for row in data["history"]:
                self.assertIsNone(row["note"])
        self.assertIsNone(self.read("6213")["D"]["data"])

    def test_path_and_text_injections(self):
        for path, value in (
            (("history", 0, "cost"), 100),
            (("history", 0, "price"), 123),  # public only in other paths
            (("broker_reports", 0, "broker"), {"credentials": "secret"}),
            (("broker_reports", 0, "source_url"), "https://docs.google.com/spreadsheets/d/private"),
            (("sources", 0, "title"), "未核准研究文字"),
            (("sources", 0, "publisher"), "API_KEY=example"),
            (("consensus_forecast", "2026_eps_range", 0), "account"),
            (("status",), "verified"),
            (("event_flags",), [{"cash": 1}]),
        ):
            with self.subTest(path=path):
                source = load("research_theses.json")
                target = source["theses"]["2303"]
                for step in path[:-1]:
                    target = target[step]
                target[path[-1]] = value
                self.write("research_theses.json", source)
                with self.assertRaises(ValueError):
                    export.export_safe(self.root)
                self.assertFalse(self.output.exists())

    def test_hidden_text_never_leaves_source(self):
        source = load("research_theses.json")
        row = source["theses"]["2303"]
        row["history"][0]["note"] = "private sentinel"
        row["last_report_note"] = None
        row["broker_reports"][1]["target_price"] = None
        self.write("research_theses.json", source)
        export.export_safe(self.root)
        block = self.read("2303")["D"]
        self.assertIn("data.last_report_note", block["missing"])
        self.assertNotIn("data.last_report_note", block["redacted"])
        self.assertNotIn("private sentinel", json.dumps(block))
        self.assertIn("data.broker_reports[1].target_price", block["missing"])
        self.assertIn("data.broker_reports[0].target_price", block["redacted"])
        self.assertNotIn("data.broker_reports[*].target_price", block["redacted"])

    def test_source_change_and_batch_rejection(self):
        source = load("pool_scores.json")
        row = export.one(source["scores"], "code", "6213")
        row["metrics"]["ma60"] = None
        row["score"] = 2.5
        self.write("pool_scores.json", source)
        export.export_safe(self.root)
        before = self.read("6213")
        self.assertIsNone(before["B"]["ma60"])
        self.assertIn("ma60", before["B"]["missing"])
        self.assertEqual(before["B"]["data"]["score"], 2.5)
        row["action"] = "帳戶私密資訊"
        self.write("pool_scores.json", source)
        with self.assertRaises(ValueError):
            export.export_safe(self.root)
        self.assertEqual(before, self.read("6213"))

    def test_dates_and_missing(self):
        source = load("prices.json")
        source["prices"] = [r for r in source["prices"] if r["id"] != "2303"]
        self.write("prices.json", source)
        report = export.export_safe(self.root, date(2026, 12, 21), date(2026, 12, 18))
        self.assertIn("data", self.read("2303")["A"]["missing"])
        self.assertIsNone(report["stocks"]["2303"]["stale"]["A"])
        self.assertEqual(report["stocks"]["2330"]["stale"],
                         {"A": True, "daily": True, "B": True, "C": True, "D": None})
        self.assertEqual(self.read("2330")["C"]["observation_date"], "20261211")
        source["updated"] = "2026-02-30 13:00"
        self.write("prices.json", source)
        with self.assertRaises(ValueError):
            export.export_safe(self.root)

    def test_incomplete_history(self):
        path = self.root / "history_data.csv"
        rows = path.read_text(encoding="utf-8-sig").splitlines()
        rows.pop(next(i for i, line in enumerate(rows) if line.startswith("2330,")))
        path.write_text("\n".join(rows), encoding="utf-8")
        with self.assertRaises(ValueError):
            export.export_safe(self.root)

    def test_stale_and_unknown_dates(self):
        doc = next(export.build(self.root))
        report = export.quality(doc, date(2026, 12, 19))
        self.assertIsNone(report["stale"]["A"])
        self.assertFalse(report["stale"]["C"])
        self.assertIsNone(report["stale"]["D"])
        self.assertTrue(export.quality(doc, date(2026, 12, 20))["stale"]["C"])

    def test_tdcc_dates(self):
        source = load("tdcc_data.json")
        weekly = source["data"]["2330"]["history"]
        weekly[1]["date"] = weekly[0]["date"]
        self.write("tdcc_data.json", source)
        with self.assertRaises(ValueError):
            export.export_safe(self.root)

    def test_output_symlink(self):
        self.output.symlink_to(ROOT / "ai_data", target_is_directory=True)
        with self.assertRaises(ValueError):
            export.export_safe(self.root)


if __name__ == "__main__":
    unittest.main()
