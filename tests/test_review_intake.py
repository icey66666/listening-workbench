"""The private publication step participates in the existing offline review fixture."""

import json
import unittest
from unittest.mock import patch

from ops import review
from tests import test_review as fixture


class ReviewIntakeTests(unittest.TestCase):
    def setUp(self):
        self.local = fixture.LocalReviewTests()
        self.addCleanup(self.local.doCleanups)
        self.local.setUp()
        self.rule = {"author": "123", "inbox": "/private/example"}
        self.proof = {"rule": self.rule, "tree": "e" * 40}
        self.cfg = dict(self.local.cfg, publish={"projects": {"demo": self.rule}})
        self.authorized = self.enterContext(
            patch.object(review.publishing, "authorized", return_value=self.rule)
        )
        self.prepare = self.enterContext(patch.object(review.publishing, "prepare", return_value=self.proof))
        self.mergeable = "clean"
        self.ci_success = True
        self.local.api.side_effect = self.reply
        review.run_once(self.cfg)
        self.local.events.clear()

    def reply(self, repo, path, method="GET", payload=None):
        response = self.local.reply(repo, path, method, payload)
        if path == "/pulls/12":
            return dict(response, mergeable_state=self.mergeable)
        if path == "/actions/runs/2" and not self.ci_success:
            return dict(response, conclusion="failure")
        if method == "PUT":
            record = self.record()
            self.assertEqual(record["stage"], "merge-requested")
            self.assertEqual(record["publication"], self.proof)
            return dict(response, sha="d" * 40)
        return response

    def record(self):
        return json.loads(self.local.state.read_text())

    def signals(self):
        return [
            body["state"] if method == "POST" and body["context"] == "workbench-data" else method
            for method, _, body in self.local.events
        ]

    def test_missing_then_staged_then_clean_with_one_review(self):
        self.prepare.side_effect = [review.intake.MissingRequest(), self.proof]
        review.run_once(self.cfg)
        self.assertEqual(self.record()["stage"], "pending-checks")
        self.assertEqual(self.signals(), ["pending"])
        self.mergeable = "unstable"
        review.run_once(self.cfg)
        self.assertEqual(self.signals(), ["pending", "success"])
        self.assertEqual(self.record()["publication"], self.proof)
        self.mergeable = "clean"
        review.run_once(self.cfg)
        self.assertEqual(self.signals(), ["pending", "success", "PUT"])
        self.assertEqual(self.local.events[-1][2], {"sha": fixture.HEAD, "merge_method": "squash"})
        self.assertEqual(self.record()["merge_sha"], "d" * 40)
        self.assertEqual(self.record()["stage"], "merged")
        self.assertEqual(self.prepare.call_count, 2)
        self.local.codex.assert_called_once()
        self.assertNotIn(self.rule["inbox"], str(self.local.events))

    def test_private_errors_are_redacted_and_do_not_repeat_status(self):
        self.prepare.side_effect = PermissionError(self.rule["inbox"])
        review.run_once(self.cfg)
        review.run_once(self.cfg)
        self.assertEqual(self.signals(), ["failure"])
        self.assertEqual(self.record()["data_error"], "PermissionError")
        self.assertNotIn(self.rule["inbox"], self.local.state.read_text())
        self.assertNotIn(self.rule["inbox"], str(self.local.events))

    def test_ci_rechecked_after_data_and_stale_grant_cannot_be_reused(self):
        self.ci_success = False
        review.run_once(self.cfg)
        self.prepare.assert_not_called()
        self.ci_success = True

        def invalidate(*args):
            self.ci_success = False
            return self.proof

        self.prepare.side_effect = invalidate
        review.run_once(self.cfg)
        self.assertEqual(self.signals(), ["success"])
        self.ci_success = True
        self.authorized.return_value = dict(self.rule, inbox="/private/reassigned")
        review.run_once(self.cfg)
        self.assertEqual(self.signals(), ["success", "failure"])
        self.cfg["publish"]["projects"].clear()
        review.run_once(self.cfg)
        self.prepare.assert_called_once()
        self.assertEqual(self.record()["stage"], "pending-checks")
        self.assertNotIn("PUT", self.signals())

    def test_status_api_outage_keeps_proof_but_cannot_request_merge(self):
        def outage(repo, path, method="GET", payload=None):
            if method == "POST" and path == f"/statuses/{fixture.HEAD}":
                raise TimeoutError
            return self.reply(repo, path, method, payload)

        self.local.api.side_effect = outage
        with self.assertRaises(TimeoutError):
            review.run_once(self.cfg)
        self.assertEqual(self.signals(), [])
        self.assertEqual(self.record()["publication"], self.proof)
        self.local.api.side_effect = self.reply
        self.mergeable = "unstable"
        review.run_once(self.cfg)
        self.assertEqual(self.signals(), ["success"])
        self.mergeable = "clean"
        review.run_once(self.cfg)
        self.assertEqual(self.signals(), ["success", "PUT"])
        self.prepare.assert_called_once()

    def test_new_unstable_or_blocked_pr_is_not_a_data_retry(self):
        self.mergeable = "unstable"
        review.run_once(self.cfg)
        self.prepare.assert_not_called()
        self.mergeable = "clean"
        self.prepare.side_effect = review.intake.MissingRequest()
        review.run_once(self.cfg)
        self.mergeable = "blocked"
        review.run_once(self.cfg)
        self.prepare.assert_called_once()
        self.assertEqual(self.signals(), ["pending"])
