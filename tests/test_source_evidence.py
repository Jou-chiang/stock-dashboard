import unittest
import source_evidence as s
from source_evidence import p


class Evidence(unittest.TestCase):
    def test_run(self):
        repo = dict(full_name=p.REPO)
        row = dict(id=1, workflow_id=s.WORKFLOWS[s.PRICE], run_attempt=1, event="schedule",
                   path=s.r.WORKFLOW, status="completed", conclusion="success",
                   head_branch="main", head_sha=p.MAIN, repository=repo, head_repository=repo)
        s.check_run(s.PRICE, row, p.MAIN, 1)
        for change in (dict(run_attempt=2), dict(id=2), dict(conclusion="failure"),
                       dict(head_sha="rebased"), dict(workflow_id=0)):
            with self.assertRaises(ValueError):
                s.check_run(s.PRICE, row | change, p.MAIN, 1)

    def test_paths(self):
        for path, producer in (("prices.json", s.PRICE), ("history_data.csv", s.POOL)):
            a = {path: ("100644", "blob", "1")}
            b = {path: ("100644", "blob", "2")}
            self.assertEqual(s.producer(a, b)[0], producer)
            with self.assertRaises(ValueError):
                s.producer(a, b | {"private": b[path]})

    def test_chain(self):
        for parents in ([], [{"sha": "wrong"}], [{"sha": "old"}, {"sha": "side"}]):
            with self.assertRaises(ValueError):
                s.check_parent(dict(parents=parents, sha="next"), "next", "old")

    def test_shrink(self):
        with self.assertRaises(ValueError):
            s.check_size("history_data.csv", b"code\n2330\n2330\n", b"code\n2330\n")
        with self.assertRaises(ValueError):
            s.check_size("pool_scores.json", p.ai.encode(dict(updated="2026", scores=[dict(code="1")])),
                         p.ai.encode(dict(updated="2026", scores=[], total=0)))

    def test_hash(self):
        from unittest.mock import patch
        with patch.object(p, "get", return_value=b"wrong"), self.assertRaises(ValueError):
            s.download("abc", "prices.json", "0"*64)
