"""Operator enrollment uses a private installation and a synthetic identity."""

import argparse
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ops import owner
from run import write


class OwnerTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = root / "operator"
        self.inbox = root / "inbox"
        self.vault = root / "vault"
        self.config = self.state / "review.json"
        runtime = root / "runtime"
        for path in [self.state, runtime, self.vault, self.inbox, self.state / "review-state"]:
            path.mkdir(mode=0o700)
        write(runtime / "projects.json", {"manual": {}})
        write(
            runtime / "credentials.json",
            {
                "codes": [
                    dict(id="a", role="developer"),
                    dict(id="b", role="annotator"),
                    dict(id="c", role="listener"),
                ]
            },
        )
        write(
            self.config,
            dict(repo="o/r", state=str(self.state / "review-state"), authors={"1": ["*"]}, auto_merge=True),
        )
        write(self.state / "deploy.json", dict(repo="o/r", state=str(self.state), runtime=str(runtime)))
        self.args = dict(
            project="voice-match", github="Example", unix="speaker", code=["a", "b"], listener=False
        )
        self.enterContext(patch.object(owner.getpass, "getpass", return_value=str(self.inbox)))
        self.enterContext(patch.object(owner, "github_id", return_value="42"))
        self.enterContext(patch.object(owner, "synced", return_value=True))
        self.enterContext(patch.object(owner.pwd, "getpwnam")).return_value.pw_uid = 123456
        # Act as an operator with read-only access to an independently owned folder.
        self.enterContext(patch.object(owner.intake, "owner"))
        self.enterContext(patch.object(os, "access", return_value=False))
        self.output = self.enterContext(patch("builtins.print"))

    def initialize(self):
        return self.manage("init", vault=str(self.vault))

    def manage(self, command, **kwargs):
        with owner.locked(self.state):
            owner.manage(self.state, argparse.Namespace(command=command, **kwargs))
        return owner.load(self.config)

    def test_second_write_failure_rolls_back_and_allows_retry(self):
        deploy = self.state / "deploy.json"
        old = self.config.read_bytes(), deploy.read_bytes()
        replace = Path.replace

        def fail_deployment_file(temp, target):
            if target == deploy:
                self.assertIn("publish", owner.load(self.config))
                raise OSError("simulated deployment config failure")
            return replace(temp, target)

        with patch.object(Path, "replace", fail_deployment_file), self.assertRaises(OSError):
            self.initialize()
        self.assertEqual((self.config.read_bytes(), deploy.read_bytes()), old)
        self.assertFalse((self.state / owner.INIT_BACKUP).exists())
        self.initialize()
        self.assertTrue(owner.load(deploy)["publisher"])

    def test_recovery_after_interruption_before_or_after_commit(self):
        backup = self.state / owner.INIT_BACKUP
        previous = owner.load(self.config)
        backup.hardlink_to(self.config)
        expected = previous | {"publish": dict(vault=str(self.vault), projects={})}
        owner.write(self.config, expected)
        self.assertEqual(self.initialize(), expected)
        self.assertTrue(owner.load(self.state / "deploy.json")["publisher"])
        self.assertFalse(backup.exists())
        owner.write(backup, previous)
        self.assertEqual(self.initialize(), expected)
        self.assertFalse(backup.exists())
        with self.assertRaises(SystemExit):
            self.initialize()

    def test_grant_pause_resume(self):
        self.initialize()
        cfg = self.manage("grant", **self.args)
        self.assertEqual(cfg["authors"], {"1": ["*"], "42": ["voice-match"]})
        self.assertEqual(
            cfg["publish"]["projects"]["voice-match"]["roles"], {"a": "developer", "b": "annotator"}
        )
        self.assertTrue(owner.load(self.state / "deploy.json")["publisher"])
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        paused = self.manage("pause", project="voice-match")
        self.assertIn("已发布任务的访问权限保持不变", self.output.call_args.args[0])
        self.assertFalse(paused["publish"]["projects"]["voice-match"]["enabled"])
        self.assertFalse(paused["authors"]["42"])
        self.assertEqual(self.manage("resume", project="voice-match"), cfg)
        with self.assertRaises(SystemExit):
            self.manage("grant", **self.args)

    def test_resume_rejects_role_swap_with_same_set_of_roles(self):
        self.initialize()
        self.manage("grant", **self.args)
        paused = self.manage("pause", project="voice-match")
        credentials = self.state.parent / "runtime" / "credentials.json"
        write(credentials, {"codes": [dict(id="a", role="annotator"), dict(id="b", role="developer")]})
        with self.assertRaises(ValueError):
            self.manage("resume", project="voice-match")
        self.assertEqual(owner.load(self.config), paused)

    def test_standard_inbox_needs_no_address_or_prompt(self):
        self.initialize()
        path = self.inbox / "speaker" / "listening-inbox" / "voice-match"
        path.mkdir(parents=True, mode=0o700)
        cfg = owner.load(self.config)
        cfg["publish"]["inbox_base"] = str(self.inbox)
        write(self.config, cfg)
        cfg = self.manage("grant", **self.args, custom_inbox=False)
        owner.getpass.getpass.assert_not_called()
        self.assertEqual(cfg["publish"]["projects"]["voice-match"]["inbox"], str(path))

    def test_existing_study_or_broader_role_denied(self):
        self.initialize()
        before = self.config.read_bytes()
        for change in (
            dict(project="manual"),
            dict(project="../sample"),
            dict(code=["a", "b", "c"]),
            dict(listener=True),
        ):
            with self.subTest(change=change), self.assertRaises((ValueError, SystemExit)):
                self.manage("grant", **(self.args | change))
            self.assertEqual(self.config.read_bytes(), before)
        with patch.object(owner.pwd, "getpwnam") as user:
            user.return_value.pw_uid = os.getuid()
            with self.assertRaises(SystemExit):
                self.manage("grant", **self.args)
