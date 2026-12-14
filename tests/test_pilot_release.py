"""Offline gate tests. Reconstruct the accepted release and check its pinned SHA."""
from datetime import date
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pilot_release as p

DAY = date(2026, 12, 14)
ENGINE = "9aa56312407901a1b6bca360e87c7e45047e0c9f"


def stage(root):
    for name in p.SOURCES:
        shutil.copyfile(p.ROOT / name, root / name)


class Release(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stage(root)
            report = p.ai.export_safe(root, DAY, pilot=True)
            cls.prev = {}
            for doc in p.ai.build(root, pilot=True):
                code = doc["code"]
                cls.prev[code] = p.ai.encode(doc)
                report["stocks"][code] = p.inspect(doc, doc, DAY)
            report.update(generated_date=report["as_of"], timezone="Asia/Taipei",
                          source_commit=ENGINE, snapshot_type="historical_only",
                          freshness="unknown", limitations=p.LIMITS,
                          counts={"PASS": 0, "PARTIAL": 12, "BLOCK": 0})
            cls.prev["quality"] = p.ai.encode(report)
            p.verify(cls.prev, p.REPORT_SHA)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        stage(self.root)
        pins = patch.dict(p.SOURCES)
        pins.start()
        self.addCleanup(pins.stop)

    def change(self, name, value):
        raw = value if isinstance(value, bytes) else p.ai.encode(value)
        (self.root / name).write_bytes(raw)
        p.SOURCES[name] = p.digest(raw)  # emulate separately reviewed inputs

    def quote(self, stamp="2026-12-14 10:00"):
        prices = p.parse((self.root / "prices.json").read_bytes())
        prices["updated"] = stamp
        next(r for r in prices["prices"] if r["id"] == "2330")["price"] += 1
        self.change("prices.json", prices)

    def candidate(self, day=DAY):
        return p.prepare(self.root, self.prev, day, ENGINE)

    def mirror(self):
        repo = self.root / "local.git"
        p.git(self.root, "init", "-q", "--bare", str(repo))
        for code, raw in self.prev.items():
            blob = p.rev(repo, "hash-object", "-w", "--stdin", raw=raw)
            p.git(repo, "update-index", "--add", "--cacheinfo", "100644", blob,
                  "ai_data/" + code + ".json")
        tree = p.rev(repo, "write-tree")
        base = p.rev(repo, "-c", "user.name=Test", "-c", "user.email=test@example.org",
                     "commit-tree", tree, "-m", "fixture")
        p.git(repo, "update-ref", p.REF, base)
        pin = patch.object(p, "PREVIOUS", base)
        pin.start()
        self.addCleanup(pin.stop)
        return repo

    def test_approved_main_download(self):
        with patch.object(p, "check_heads"), patch.object(p, "get", side_effect=lambda url:
                (p.ROOT / url.split("/")[-1]).read_bytes()) as get:
            p.sync(self.root)
            self.assertEqual({call.args[0] for call in get.call_args_list},
                             {f"https://raw.githubusercontent.com/{p.REPO}/{p.MAIN}/{n}"
                              for n in p.SOURCES})

    def test_failed_run(self):
        refs = f"{p.MAIN}\trefs/heads/main\n{p.PREVIOUS}\t{p.REF}"
        run = dict(id=p.RUNS["fetch_prices"], head_branch="main", status="completed", run_attempt=1,
                   conclusion="failure")
        with patch.object(p, "rev", return_value=refs), patch.object(
                p, "get", return_value=p.ai.encode({"workflow_runs": [run]})):
            with self.assertRaisesRegex(ValueError, "producer"):
                p.sync(self.root)

        for change in ({"id": run["id"] + 1}, {"run_attempt": 2}):
            updated = dict(run, conclusion="success", **change)
            with patch.object(p, "rev", return_value=refs), patch.object(
                    p, "get", return_value=p.ai.encode({"workflow_runs": [updated]})):
                with self.assertRaisesRegex(ValueError, "approval update required"):
                    p.sync(self.root)

    def test_partial_download(self):
        with patch.object(p, "check_heads"), patch.object(p, "get", side_effect=[
                (p.ROOT / "prices.json").read_bytes(), TimeoutError()]):
            with self.assertRaises(TimeoutError):
                p.sync(self.root)

    def test_bad_download(self):
        with patch.object(p, "check_heads"), patch.object(p, "get", return_value=b"{}"):
            with self.assertRaisesRegex(ValueError, "source mismatch"):
                p.sync(self.root)

    def test_download_failure_no_bootstrap(self):
        with patch.object(p, "git", side_effect=TimeoutError()), self.assertRaises(TimeoutError):
            p.fetch_previous(self.root)

    def test_partial_scores(self):
        name = "pool_scores.json"
        data = p.parse((self.root / name).read_bytes())
        data["scores"].pop()
        self.change(name, data)
        with self.assertRaisesRegex(ValueError, "partial source"):
            self.candidate()

    def test_gate(self):
        q = dict(flags=[], future_dates=[], stale=dict(A=False, B=False, C=False, D=False, daily=False))
        self.assertEqual(p.grade(q), "PASS")
        q["stale"]["A"] = None
        self.assertEqual(p.grade(q), "PARTIAL")
        q["flags"].append("B_unaligned")
        with self.assertRaisesRegex(ValueError, "BLOCK"):
            p.grade(q)

    def test_previous_missing_or_corrupt(self):
        for code in ("quality", "2317"):
            for raw in (None, b"{}"):
                damaged = self.prev.copy()
                if raw is None:
                    del damaged[code]
                else:
                    damaged[code] = raw
                with self.assertRaises(ValueError):
                    p.prepare(self.root, damaged, DAY, ENGINE)

    def test_regression(self):
        self.quote("2026-12-10 15:56")
        with self.assertRaisesRegex(ValueError, "regression"):
            self.candidate()

    def test_jump(self):
        self.quote("2027-01-13 10:00")
        with self.assertRaisesRegex(ValueError, "jump"):
            self.candidate(date(2027, 1, 13))

    def test_shrink(self):
        name = "tdcc_data.json"
        data = p.parse((self.root / name).read_bytes())
        data["data"]["2382"]["history"].pop(0)
        self.change(name, data)
        with self.assertRaisesRegex(ValueError, "shrank"):
            self.candidate()

    def test_private_field(self):
        name = "research_theses.json"
        data = p.parse((self.root / name).read_bytes())
        data["theses"]["2317"]["broker_reports"][0]["account"] = "private"
        self.change(name, data)
        with self.assertRaises(ValueError):
            self.candidate()

    def test_masked_research(self):
        name = "research_theses.json"
        data = p.parse((self.root / name).read_bytes())
        data["theses"]["2317"]["thesis_points"]["bull"] = "unauthorized"
        self.change(name, data)
        self.assertEqual(self.candidate()["2317"], self.prev["2317"])

    def test_noop_and_repeat(self):
        repo = self.mirror()
        for day in (DAY, date(2026, 12, 15)):
            with tempfile.TemporaryDirectory() as tmp:
                stage(Path(tmp))
                self.assertEqual(p.simulate(repo, Path(tmp), day, ENGINE, lambda: None), p.PREVIOUS)
        self.assertEqual(p.rev(repo, "rev-list", "--count", p.REF), "1")

    def test_quality_transition(self):
        repo = self.mirror()
        sha = p.simulate(repo, self.root, date(2026, 12, 20), ENGINE, lambda: None)
        batch = p.read_tree(repo, sha)
        self.assertEqual([k for k in batch if batch[k] != self.prev[k]], ["quality"])
        report = p.parse(batch["quality"])
        self.assertTrue(report["stocks"]["2382"]["stale"]["C"])
        self.assertIsNone(report["market_date"])
        self.assertNotIn("0050", batch)

    def test_single_commit(self):
        repo = self.mirror()
        self.quote()
        sha = p.simulate(repo, self.root, DAY, ENGINE, lambda: None)
        self.assertEqual(p.rev(repo, "rev-parse", p.REF + "^"), p.PREVIOUS)
        batch = p.read_tree(repo, sha)
        self.assertNotEqual(batch["2330"], self.prev["2330"])
        self.assertEqual(p.parse(batch["2330"])["B"], p.parse(self.prev["2330"])["B"])
        self.assertEqual(p.read_tree(repo, p.PREVIOUS), self.prev)

        with tempfile.TemporaryDirectory() as tmp, patch.object(p, "PREVIOUS", sha), \
                patch.object(p, "REPORT_SHA", p.digest(batch["quality"])):
            for name in p.SOURCES:
                shutil.copyfile(self.root / name, Path(tmp) / name)
            self.assertEqual(p.simulate(repo, Path(tmp), DAY, ENGINE, lambda: None), sha)
            self.assertEqual(p.rev(repo, "rev-list", "--count", p.REF), "2")

    def test_concurrent_writer(self):
        repo = self.mirror()
        self.quote()
        other = p.rev(repo, "-c", "user.name=Other", "-c", "user.email=test@example.org",
                      "commit-tree", p.rev(repo, "rev-parse", p.REF + "^{tree}"),
                      "-p", p.PREVIOUS, "-m", "concurrent release")

        def race():
            p.git(repo, "update-ref", p.REF, other, p.PREVIOUS)

        with self.assertRaises(subprocess.CalledProcessError):
            p.simulate(repo, self.root, DAY, ENGINE, race)
        self.assertEqual(p.rev(repo, "rev-parse", p.REF), other)
        self.assertEqual(p.read_tree(repo, p.PREVIOUS), self.prev)

    def test_rejected_write(self):
        repo = self.mirror()
        self.quote()
        original = p.git
        def reject(root, *args, **kwargs):
            if args[0] == "update-ref":
                raise PermissionError()
            return original(root, *args, **kwargs)
        with patch.object(p, "git", side_effect=reject), self.assertRaises(PermissionError):
            p.simulate(repo, self.root, DAY, ENGINE, lambda: None)
        self.assertEqual(p.read_tree(repo, p.REF), self.prev)


if __name__ == "__main__":
    unittest.main()
