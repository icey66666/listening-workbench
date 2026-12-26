"""The private publication step participates in the existing offline review fixture."""

import fcntl
import json
import os
import sys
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
        base = self.cfg["state"].parent / fixture.BASE
        base.mkdir()
        self.current = self.cfg["state"].parent / "current"
        self.current.symlink_to(base)
        self.recheck = self.enterContext(patch.object(review.publishing, "recheck"))
        self.authorized = self.enterContext(
            patch.object(review.publishing, "authorized", return_value=self.rule)
        )
        self.prepare = self.enterContext(patch.object(review.publishing, "prepare", return_value=self.proof))
        self.mergeable = "clean"
        self.ci_success = True
        self.reviews = 2
        self.local.api.side_effect = self.reply
        review.run_once(self.cfg)
        self.dispatch = self.local.events.pop()[2]["inputs"]

    def reply(self, repo, path, method="GET", payload=None):
        response = self.local.reply(repo, path, method, payload)
        if "/statuses?" in path:
            response[0]["description"] = f"{self.reviews} review(s) passed against {fixture.BASE[:12]}"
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

    def test_prune_runs_under_review_lock_only_when_publishing_is_enabled(self):
        events = []

        def prune(cfg):
            with (cfg["state"] / "lock").open("a") as other:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            events.append("prune")

        with (
            patch.object(sys, "argv", ["review", "--config", str(self.local.config)]),
            patch.dict(os.environ),
            patch.object(os, "umask"),
            patch.object(review.publishing, "prune", side_effect=prune),
            patch.object(review, "run_once", side_effect=lambda cfg: events.append("run")),
        ):
            review.main()
            config = json.loads(self.local.config.read_text())
            config["publish"] = self.cfg["publish"]
            self.local.config.write_text(json.dumps(config))
            review.main()
        self.assertEqual(events, ["run", "prune", "run"])

    def test_two_independent_prompts_and_two_matching_reports(self):
        first, second = [call.args[0] for call in self.local.codex.call_args_list]
        self.assertIn(review.gate.LENSES["primary"], first)
        self.assertIn(review.gate.LENSES["secondary"], second)
        self.assertIn("required_reviews=2", first)
        self.assertIn("required_reviews=2", second)
        self.assertNotIn(self.dispatch["primary"], second)
        for name in ("primary", "secondary"):
            self.assertEqual(json.loads(self.dispatch[name]), fixture.PASS)
        self.assertEqual(self.record()["reports"], [fixture.PASS, fixture.PASS])
        self.reviews = 1
        review.run_once(self.cfg)
        self.prepare.assert_not_called()
        self.reviews = 2
        review.run_once(self.cfg)
        self.assertEqual(self.signals(), ["success", "PUT"])

    def test_missing_negative_stale_or_expired_reviews_never_reach_intake(self):
        record = self.record()
        for reports in (
            [fixture.PASS],
            [fixture.PASS, dict(fixture.PASS, decision="changes", findings=["please revise"])],
            [fixture.PASS, dict(fixture.PASS, head="f" * 40)],
            [dict(fixture.PASS, base="f" * 40), fixture.PASS],
        ):
            review.save(self.local.state, dict(record, reports=reports))
            review.run_once(self.cfg)
        review.save(self.local.state, dict(record, created=0))
        review.run_once(self.cfg)
        self.assertEqual(self.record()["stage"], "expired")
        self.prepare.assert_not_called()
        self.assertEqual(self.signals(), [])

    def test_expiration_during_intake_prevents_merge(self):
        def expire(cfg, record):
            record["created"] = 0

        self.recheck.side_effect = expire
        review.run_once(self.cfg)
        self.assertEqual(self.record()["stage"], "expired")
        self.assertNotIn("PUT", self.signals())

    def test_pending_deployment_cannot_be_skipped(self):
        self.current.unlink()
        self.current.symlink_to(self.cfg["state"])
        review.run_once(self.cfg)
        self.prepare.assert_not_called()
        self.current.unlink()
        self.current.symlink_to(self.current.parent / fixture.BASE)
        self.recheck.side_effect = lambda *_: self.current.unlink()
        review.run_once(self.cfg)
        self.assertNotIn("PUT", self.signals())

    def test_recheck_rejects_a_previously_staged_copy(self):
        self.prepare.side_effect = [review.intake.MissingRequest(), self.proof]
        review.run_once(self.cfg)
        self.mergeable = "unstable"
        review.run_once(self.cfg)
        self.recheck.side_effect = ValueError("expired")
        self.mergeable = "clean"
        review.run_once(self.cfg)
        self.assertEqual(self.signals(), ["pending", "success", "failure"])
        self.assertEqual(self.recheck.call_count, 2)

    def test_missing_then_staged_then_clean_without_repeating_reviews(self):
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
        self.assertEqual(self.local.codex.call_count, 2)
        self.assertEqual(self.recheck.call_count, 2)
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
