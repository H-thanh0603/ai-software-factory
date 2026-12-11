import contextlib
import io
import json
import unittest
from unittest.mock import patch

from ram_release_lab import LabError, main, run_lab


class RamReleaseLabTests(unittest.TestCase):
    def test_exact_release_and_rollback_for_real_packaged_synthetic_app(self):
        evidence = run_lab()
        self.assertTrue(evidence["ok"])
        self.assertFalse(evidence["live_deployment"])
        self.assertEqual(evidence["provider_calls"], 0)
        self.assertEqual(set(evidence["blocked"].values()), {"blocked"})
        self.assertEqual(len(evidence["blocked"]), 5)
        previous = evidence["previous"]["identity"]
        candidate = evidence["candidate"]["identity"]
        self.assertNotEqual(previous["sha"], candidate["sha"])
        self.assertNotEqual(previous["archive_sha256"], candidate["archive_sha256"])
        self.assertIs(evidence["candidate"]["staging"]["passed"], True)
        self.assertEqual(evidence["candidate"]["active_after"]["cases"], 11)
        self.assertEqual(evidence["candidate"]["active_after"]["ambiguous_result"], ["needs_confirmation", None])
        self.assertEqual(evidence["candidate"]["active_after"]["refresh_result"], ["same_generation", "generation_only"])
        self.assertFalse(evidence["incident"]["passed"])
        self.assertEqual(evidence["incident"]["runtime_state"], "catalog_profile_unavailable")
        self.assertEqual(evidence["rollback"]["restored_identity"], previous)
        self.assertIs(evidence["rollback"]["probe"]["passed"], True)
        self.assertEqual(evidence["rollback"]["probe"]["refresh_result"], ["needs_confirmation", None])

    def test_cli_returns_nonzero_and_structured_error(self):
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream), patch("ram_release_lab.run_lab", side_effect=LabError("proof missing")):
            self.assertEqual(main(), 1)
        self.assertEqual(json.loads(stream.getvalue())["reason"], "proof missing")


if __name__ == "__main__":
    unittest.main()
