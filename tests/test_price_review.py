"""Offline rejection cases. Live review separately reads the requested GitHub run."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import price_review as r
from price_review import p


class Review(unittest.TestCase):
    def setUp(self):
        repo = {"full_name": p.REPO}
        self.run = dict(id=49316037541, workflow_id=248220495, path=r.WORKFLOW,
                        run_attempt=1, head_sha=p.MAIN, head_branch="main", event="schedule",
                        status="completed", conclusion="success", repository=repo, head_repository=repo)

    def test_run(self):
        r.check_run(self.run, self.run["id"])
        for key, value in dict(id=1, run_attempt=2, path="other", head_sha="0"*40,
                               status="pending", conclusion="failure", workflow_id=3).items():
            with self.subTest(key=key), self.assertRaises(ValueError):
                r.check_run(dict(self.run, **{key: value}), self.run["id"])

    def test_missing_proof(self):
        evidence = dict(run=self.run["id"], sources=p.SOURCES)
        receipt, status = r.decision(evidence, None)
        self.assertEqual(status, "pending_manual_review")
        approval = dict(receipt_sha256=receipt)
        self.assertEqual(r.decision(evidence, approval)[1], "receipt_match_only")
        with self.assertRaises(ValueError):
            r.decision(dict(evidence, run=42), approval)

    def test_tree_scope(self):
        before = {"prices.json": ("100644", "blob", "old"), "nested": ("040000", "tree", "a")}
        after = dict(before, **{"prices.json": ("100644", "blob", "new")})
        r.check_diff(before, after)
        for extra in ({"private": "bad"}, {"nested": ("040000", "tree", "b")},
                      {"prices.json": ("120000", "blob", "new")}):
            with self.assertRaises(ValueError):
                r.check_diff(before, after | extra)

    def test_rollback(self):
        with patch.object(p, "rev", return_value=f"{p.PREVIOUS} {p.REF}\n{p.MAIN} refs/heads/main"):
            with self.assertRaises(ValueError):
                r.heads()
        with patch.object(r, "live", return_value=self.run), patch.object(
                r, "api", return_value={"sha": "child", "parents": [{"sha": "unapproved"}]}):
            with self.assertRaisesRegex(ValueError, "direct child"):
                r.collect(None, self.run["id"], "child")

    def test_quote(self):
        old = (p.ROOT / "prices.json").read_bytes()
        new = p.parse(old)
        new["updated"] = "2026-12-14 15:01"
        row = next(x for x in new["prices"] if x["id"] == "2330")
        row["price"] = 2050
        self.assertEqual(r.compare(old, p.ai.encode(new)), {"2330"})
        with self.assertRaises(ValueError):
            r.compare(p.ai.encode(new), old)
        row["private"] = "forbidden"
        with self.assertRaises(ValueError):
            r.compare(old, p.ai.encode(new))

    def test_concurrent_change(self):
        with patch.object(r, "heads", return_value="other"), self.assertRaisesRegex(
                ValueError, "changed during review"):
            r.live(self.run["id"], "original")

    def test_api_failure(self):
        with patch.object(r, "heads", return_value="same"), patch.object(
                r, "api", side_effect=TimeoutError()), self.assertRaises(TimeoutError):
            r.live(self.run["id"], "same")


if __name__ == "__main__":
    unittest.main()
