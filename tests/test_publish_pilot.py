"""All writes target temporary bare repositories. No GitHub credentials."""
from pathlib import Path
from subprocess import CalledProcessError
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import publish_pilot as pub
from publish_pilot import p


class Publication(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.remote = root / "remote.git"
        self.repo = root / "local.git"
        for folder in (self.remote, self.repo):
            p.git(root, "init", "-q", "--bare", str(folder))
        tree = p.rev(self.remote, "mktree", raw=b"")
        base = p.rev(self.remote, "-c", "user.name=Fixture", "-c", "user.email=test@example.org",
                     "commit-tree", tree, "-m", "test base")
        p.git(self.remote, "update-ref", p.REF, base)
        pins = patch.multiple(p, URL=str(self.remote), PREVIOUS=base)
        pins.start()
        self.addCleanup(pins.stop)
        p.fetch_previous(self.repo)
        self.batch = {code: p.ai.encode({"code": code}) for code in p.CODES}
        self.batch["quality"] = p.ai.encode({
            "stocks": {k: {"sha256": p.digest(v)} for k, v in self.batch.items()},
            "unsupported": {"0050": {"type": "ETF", "reason": "no_approved_source"}}})
        self.commit = pub.candidate(self.repo, self.batch, 1700000000)

    def test_receipt_is_not_consent(self):
        with patch.object(sys.stdin, "isatty", return_value=False), self.assertRaises(ValueError):
            pub.authorize(self.commit)
        with patch.dict("os.environ", {"CI": "", "GITHUB_ACTIONS": ""}), patch.object(
                sys.stdin, "isatty", return_value=True), patch("builtins.input", return_value=pub.RECEIPT):
            with self.assertRaises(ValueError):
                pub.authorize(self.commit)
        self.assertEqual(pub.remote_head(p.REF), p.PREVIOUS)

    def test_reproducible(self):
        self.assertEqual(pub.candidate(self.repo, self.batch, 1700000000), self.commit)
        with self.assertRaises(ValueError):
            pub.candidate(self.repo, self.batch | {"private": b"bad"}, 1700000000)

    def test_atomic_and_raw(self):
        def raw(url):
            self.assertIn("/" + self.commit + "/ai_data/", url)
            return p.git(self.remote, "show", self.commit + ":ai_data/" + url.split("/")[-1])
        with patch.object(pub, "authorize"), patch.object(p, "get", side_effect=raw) as get:
            pub.deliver(self.repo, self.commit, self.batch, lambda: None)
            self.assertEqual(get.call_count, 13)
        self.assertEqual(p.rev(self.remote, "rev-parse", p.REF + "^"), p.PREVIOUS)
        self.assertEqual(p.rev(self.remote, "for-each-ref", "--format=%(refname)"), p.REF)
        with self.assertRaises(ValueError):
            pub.push_once(self.repo, self.commit)

    def test_denied(self):
        hook = self.remote / "hooks/pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o700)
        with self.assertRaises(CalledProcessError):
            pub.push_once(self.repo, self.commit)
        self.assertEqual(pub.remote_head(p.REF), p.PREVIOUS)

    def test_other_writer(self):
        other = pub.candidate(self.remote, self.batch, 1700000001)
        p.git(self.remote, "update-ref", p.REF, other, p.PREVIOUS)
        with self.assertRaises(ValueError):
            pub.push_once(self.repo, self.commit)
        self.assertEqual(pub.remote_head(p.REF), other)

    def test_deleted_during_push(self):
        p.git(self.remote, "update-ref", "-d", p.REF, p.PREVIOUS)
        with patch.object(pub, "remote_head", return_value=p.PREVIOUS), self.assertRaises(CalledProcessError):
            pub.push_once(self.repo, self.commit)
        self.assertFalse(p.rev(self.remote, "for-each-ref"))

    def test_recheck_failure(self):
        def fail():
            raise TimeoutError()
        with patch.object(pub, "authorize"), self.assertRaises(TimeoutError):
            pub.deliver(self.repo, self.commit, self.batch, fail)
        self.assertEqual(pub.remote_head(p.REF), p.PREVIOUS)

    def test_raw_mismatch_keeps_parent(self):
        with patch.object(pub, "authorize"), patch.object(p, "get", return_value=b"{}"), self.assertRaises(
                ValueError):
            pub.deliver(self.repo, self.commit, self.batch, lambda: None)
        self.assertEqual(pub.remote_head(p.REF), self.commit)
        self.assertEqual(p.rev(self.remote, "rev-parse", p.REF + "^"), p.PREVIOUS)
        # Exercise recovery by appending the parent's tree without rewriting history.
        tree = p.rev(self.remote, "rev-parse", p.PREVIOUS + "^{tree}")
        restore = p.rev(self.remote, "-c", "user.name=Fixture", "-c", "user.email=test@example.org",
                        "commit-tree", tree, "-p", self.commit, "-m", "restore")
        p.git(self.remote, "update-ref", p.REF, restore, self.commit)
        self.assertEqual(p.rev(self.remote, "rev-parse", p.REF + "^{tree}"), tree)


if __name__ == "__main__":
    unittest.main()
