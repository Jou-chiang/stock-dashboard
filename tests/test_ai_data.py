"""Validate the three checked-in candidates independently of the exporter."""
import csv
import json
import sys
import unittest
import tempfile
import shutil
from hashlib import sha256
from datetime import date
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import export_ai_data as export
from ai_data_policy import approved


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

                self.assertEqual(set(doc), {"code", "A", "B", "C", "D", "daily"})
                self.assertRegex(doc["code"], r"^[0-9]{4}$")
                price, = [x for x in a["prices"] if x["id"] == code]
                score, = [x for x in b["scores"] if x["code"] == code]
                bars = [{"date": r["date"], **{key: float(r[key]) for key in
                         ("open", "high", "low", "close", "volume")}}
                        for r in rows if r["code"] == code]
                thesis = d["theses"].get(code)
                if thesis:
                    export.redact(thesis)
                expected = {
                    "A": ("prices.json", a["updated"], price),
                    "B": ("pool_scores.json", score["updated"], score),
                    "C": ("tdcc_data.json", c["last_updated"], c["data"][code]),
                    "D": ("research_theses.json", d["last_updated"], thesis),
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


class Sandbox(unittest.TestCase):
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


class FixedInputs(Sandbox):
    def setUp(self):
        super().setUp()
        # Reconstruct fixed inputs from approved fixtures, independent of live sources.
        docs = [approved(code) for code in export.APPROVED]
        a, b, c, d = (docs[0][key] for key in "ABCD")
        self.write("prices.json", dict(updated=a["updated"], prices=[j["A"]["data"] for j in docs]))
        self.write("pool_scores.json", dict(price_basis=b["price_basis"],
                                             scores=[j["B"]["data"] for j in docs]))
        self.write("tdcc_data.json", dict(last_updated=c["updated"],
                                           data={j["code"]: j["C"]["data"] for j in docs}))
        theses = {}
        for j in docs:
            t = j["D"]["data"]
            if not t:
                continue
            t["thesis_points"] = dict.fromkeys(t["thesis_points"], "hidden")
            t["catalysts"] = ["hidden"] * len(t["catalysts"])
            t["last_report_note"] = "hidden"
            for row in t["broker_reports"]:
                row.update(broker="hidden", rating="hidden", target_price=1)
            for row in t["history"]:
                row["note"] = "hidden"
            theses[j["code"]] = t
        self.write("research_theses.json", dict(last_updated=d["updated"], theses=theses))
        with (self.root / "history_data.csv").open("w", newline="") as f:
            writer = csv.DictWriter(f, ["code", "date", *export.OHLCV])
            writer.writeheader()
            for j in docs:
                writer.writerows(dict(code=j["code"], **bar) for bar in j["daily"]["data"])

        self.sources = {p.name: p.read_bytes() for p in self.root.glob("*.json")}

    def load(self, name):
        return json.loads(self.sources[name])


class SafeExport(FixedInputs):
    def test_exact_bytes_and_repeat(self):
        snapshots = []
        for _ in range(2):
            export.export_safe(self.root, date(2026, 12, 14))
            snapshots.append((self.public / "quality.json").read_bytes())
            self.assertEqual(sorted(p.name for p in self.public.iterdir()),
                             ["2303.json", "2330.json", "6213.json", "quality.json"])
            for code, (fixture, _) in export.APPROVED.items():
                self.assertEqual((self.public / (code + ".json")).read_bytes(),
                                 (ROOT / "ai_data" / fixture).read_bytes())
        self.assertEqual(*snapshots)
        self.assertFalse((self.root / "ai_data").exists())

    def test_research(self):
        export.export_safe(self.root)
        for code in ("2330", "2303"):
            original = self.load("research_theses.json")["theses"][code]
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
                source = self.load("research_theses.json")
                target = source["theses"]["2303"]
                for step in path[:-1]:
                    target = target[step]
                target[path[-1]] = value
                self.write("research_theses.json", source)
                with self.assertRaises(ValueError):
                    export.export_safe(self.root)
                self.assertFalse(self.output.exists())

    def test_hidden_text_never_leaves_source(self):
        source = self.load("research_theses.json")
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
        source = self.load("pool_scores.json")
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
        source = self.load("prices.json")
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
        source = self.load("tdcc_data.json")
        weekly = source["data"]["2330"]["history"]
        weekly[1]["date"] = weekly[0]["date"]
        self.write("tdcc_data.json", source)
        with self.assertRaises(ValueError):
            export.export_safe(self.root)

    def test_output_symlink(self):
        self.output.symlink_to(ROOT / "ai_data", target_is_directory=True)
        with self.assertRaises(ValueError):
            export.export_safe(self.root)


class Dynamic(FixedInputs):
    def test_roll_forward_all_three(self):
        export.export_safe(self.root, date(2026, 12, 14))
        a, b, c, d = [self.load(name) for name in ("prices.json", "pool_scores.json",
                                             "tdcc_data.json", "research_theses.json")]
        a["updated"] = "2026-12-18 14:01"
        c["last_updated"] = "20261218"
        d["last_updated"] = "2026-12-18"
        path = self.root / "history_data.csv"
        with path.open(encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        for code in export.APPROVED:
            price = export.one(a["prices"], "id", code)
            price["price"] += 2
            price["reference"] = price["price"] - 1
            bars = [row for row in rows if row["code"] == code]
            rows.remove(bars[0])
            rows.append(dict(bars[-1], date="2026-12-18", high=price["price"] + 1,
                             close=price["price"], volume=12345))
            score = export.one(b["scores"], "code", code)
            score.update(price=price["price"], volume=12345, updated="2026-12-18",
                         score=3.5, strategy="breakout", strategies=["breakout"],
                         risk="mid", risk_reasons=["爆量長上影"], action="觀察名單",
                         excluded=False, exclude_reasons=[])
            score["metrics"].update(ma60=123.45, inst_reversal="notice")
            tdcc = c["data"][code]
            tdcc["latest"].update(date="20261218", retail_people=12345)
            tdcc["history"].append(tdcc["latest"])
            if code in d["theses"]:
                d["theses"][code]["consensus_forecast"].update(as_of="2026-12-18",
                                                               target_pe_range=[12, 20])
        with path.open("w", newline="") as f:
            writer = csv.DictWriter(f, rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)
        self.write("prices.json", a)
        self.write("pool_scores.json", b)
        self.write("tdcc_data.json", c)
        self.write("research_theses.json", d)
        day = date(2026, 12, 18)
        report = export.export_safe(self.root, day, day)
        self.assertEqual(report, self.read("quality"))
        for code in export.APPROVED:
            doc = self.read(code)
            self.assertEqual(doc["A"]["data"], export.one(a["prices"], "id", code))
            self.assertEqual(doc["B"]["data"], export.one(b["scores"], "code", code))
            self.assertEqual(doc["B"]["trading_date"], day.isoformat())
            self.assertEqual(doc["C"]["data"], c["data"][code])
            self.assertEqual(len(doc["daily"]["data"]), 120)
            self.assertEqual(doc["daily"]["data"][-1]["volume"], 12345)
            self.assertEqual(report["stocks"][code]["weekly_count"], 31)
            self.assertEqual(report["stocks"][code]["sha256"], sha256(export.encode(doc)).hexdigest())
            if code != "6213":
                self.assertEqual(doc["D"]["forecast_as_of"], day.isoformat())
        stat = {f: f.stat().st_mtime_ns for f in self.public.iterdir()}
        export.export_safe(self.root, day, day)
        self.assertEqual(stat, {f: f.stat().st_mtime_ns for f in self.public.iterdir()})

    def test_reject_bad_refresh(self):
        export.export_safe(self.root)
        before = {f: f.read_bytes() for f in self.public.iterdir()}
        for name, change in (
            ("prices.json", lambda a: a.update(updated="2020-01-01 10:00")),
            ("prices.json", lambda a: a.update(prices=[])),
            ("prices.json", lambda a: a.update(updated="2099-01-01 10:00")),
            ("pool_scores.json", lambda b: export.one(b["scores"], "code", "2303").update(price=1)),
            ("pool_scores.json", lambda b: export.one(b["scores"], "code", "2330").update(
                risk_reasons=["private free text"])),
            ("tdcc_data.json", lambda c: c["data"]["6213"]["history"].pop(1)),
        ):
            with self.subTest(name=name):
                src = self.load(name)
                change(src)
                self.write(name, src)
                with self.assertRaises(ValueError):
                    export.export_safe(self.root)
                self.assertEqual(before, {f: f.read_bytes() for f in self.public.iterdir()})
                self.write(name, self.load(name))
        (self.root / "prices.json").unlink()
        with self.assertRaises(FileNotFoundError):
            export.export_safe(self.root)
        self.assertEqual(before, {f: f.read_bytes() for f in self.public.iterdir()})

    def test_intraday_does_not_refresh_scores(self):
        a = self.load("prices.json")
        a["updated"] = "2026-12-14 10:00"
        export.one(a["prices"], "id", "2330")["price"] += 1
        self.write("prices.json", a)
        day = date(2026, 12, 14)
        q = export.export_safe(self.root, day, day)["stocks"]
        self.assertFalse(q["2330"]["stale"]["A"])
        self.assertTrue(q["2330"]["stale"]["B"])
        self.assertIn("D_forecast_after_file", q["2303"]["flags"])
        self.assertEqual(self.read("2330")["B"]["data"],
                         export.one(self.load("pool_scores.json")["scores"], "code", "2330"))


    def test_first_run_conflicts(self):
        b = self.load("pool_scores.json")
        b["scores"][0]["price"] += 1
        self.write("pool_scores.json", b)
        c = self.load("tdcc_data.json")
        c["last_updated"] = "20261212"
        self.write("tdcc_data.json", c)
        day = date(2026, 12, 11)
        q = export.export_safe(self.root, date(2026, 12, 14), day)["stocks"]["2330"]
        self.assertIn("B_unaligned", q["flags"])
        self.assertIn("C_observation_mismatch", q["flags"])
        self.assertIsNone(q["stale"]["B"])
        self.assertIsNone(q["stale"]["C"])

    def test_market_reference_rollback(self):
        day = date(2026, 12, 14)
        export.export_safe(self.root, day, day)
        with self.assertRaises(ValueError):
            export.export_safe(self.root, day, date(2026, 12, 11))

    def test_damaged_previous_candidate(self):
        export.export_safe(self.root)
        (self.public / "2330.json").write_bytes(b"{}")
        with self.assertRaises(ValueError):
            export.export_safe(self.root)


class Pilot(Sandbox):
    def setUp(self):
        super().setUp()
        for name in ("pool.json", "stocks.json"):
            shutil.copyfile(ROOT / name, self.root / name)
        self.public = self.root / ".ai_pilot/public"

    def test_coverage_and_parity(self):
        report = export.export_safe(self.root, pilot=True)
        self.assertEqual(self.read("quality"), report)
        self.assertEqual(report["unsupported"]["0050"]["type"], "ETF")
        self.assertFalse((self.public / "0050.json").exists())
        self.assertFalse((self.root / ".ai_export").exists())
        codes = set(export.CODES) | set(export.PILOT)
        self.assertEqual(set(report["stocks"]), codes)
        self.assertEqual({p.stem for p in self.public.glob("*.json")}, codes | {"quality"})
        a, b = load("prices.json"), load("pool_scores.json")
        c, d = load("tdcc_data.json"), load("research_theses.json")
        with (self.root / "history_data.csv").open(encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        for code in codes:
            doc = self.read(code)
            q = report["stocks"][code]
            self.assertEqual(q["sha256"], sha256(export.encode(doc)).hexdigest())
            self.assertEqual(doc["A"]["data"], export.one(a["prices"], "id", code))
            self.assertEqual(doc["B"]["data"], export.one(b["scores"], "code", code))
            self.assertEqual(doc["C"]["data"], c["data"].get(code))
            bars = [dict(date=r["date"], **{k: float(r[k]) for k in export.OHLCV})
                    for r in rows if r["code"] == code]
            self.assertEqual(doc["daily"]["data"], bars or None)
            self.assertEqual(q["daily_count"], len(bars))
            if len(bars) < 120:
                self.assertIn("insufficient_history", q["flags"])
            for key in ("A", "B", "C", "D", "daily"):
                if doc[key]["data"] is None:
                    self.assertIn(key + "_missing", q["flags"])
            if code in d["theses"]:
                t = doc["D"]["data"]
                self.assertEqual(t["consensus_forecast"], d["theses"][code]["consensus_forecast"])
                self.assertEqual(t["status"], "draft")
                self.assertIsNone(t["last_report_note"])
                self.assertTrue(all(r["target_price"] is None for r in t["broker_reports"]))
                self.assertTrue(all(v is None for v in t["thesis_points"].values()))
            else:
                self.assertIsNone(doc["D"]["data"])

    def test_public_list_gate(self):
        self.write("stocks.json", [])
        with self.assertRaises(ValueError):
            export.export_safe(self.root, pilot=True)
        self.assertFalse(self.public.exists())

    def test_unknown_pilot_fields_rejected(self):
        source = load("pool_scores.json")
        export.one(source["scores"], "code", "1216")["metrics"]["account"] = 1
        self.write("pool_scores.json", source)
        with self.assertRaises(ValueError):
            export.export_safe(self.root, pilot=True)
        self.assertFalse(self.public.exists())


if __name__ == "__main__":
    unittest.main()
