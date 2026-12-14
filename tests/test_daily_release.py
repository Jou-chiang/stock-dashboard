from datetime import date
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import daily_release as d
from test_release_state import fixture
from daily_release import p


class Shadow(unittest.TestCase):
    def test_staging_integrity(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            for k in p.SOURCES:
                (path / k).write_bytes(b"corrupt")
            with self.assertRaisesRegex(ValueError, "input modified"):
                d.generate(path, {"quality": b"{}"}, {"sources": p.SOURCES}, date(2026, 12, 15))

    def test_fetch_failure(self):
        with patch.object(d.state, "baseline", side_effect=TimeoutError()), patch.object(
                d, "generate") as build, self.assertRaises(TimeoutError):
            d.shadow()
        build.assert_not_called()

    def test_shadow_replay(self):
        before = fixture(date(2026, 12, 14))
        after = fixture(date(2026, 12, 15))
        q = p.parse(before["quality"])
        q["source_review"] = {}
        before["quality"] = p.ai.encode(q)
        anchor = d.state.Record(d.state.INITIAL.release, p.digest(before["quality"]), d.state.INITIAL.source)
        ev = dict(run=1, output=anchor.source, replay=True, evidence_matched=True)
        with patch.object(d.state, "INITIAL", anchor), patch.object(d.state, "baseline", return_value=before), \
                patch.object(d.state, "head", return_value=anchor.release), \
                patch.object(d.source, "observe", return_value=(anchor.source, {})) as observe, \
                patch.object(d.source, "validate", return_value=ev), \
                patch.object(d.dates, "probe", return_value="unknown"), patch.object(d, "generate", return_value=after):
            report = d.shadow()
            self.assertEqual(report["decision"], "NO CHANGE")
            self.assertFalse(report["publication_allowed"])
            observe.side_effect = [(anchor.source, {}), ("moved", {})]
            with self.assertRaisesRegex(ValueError, "upstream changed"):
                d.shadow()
