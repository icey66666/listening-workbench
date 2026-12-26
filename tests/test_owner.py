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
        self.enterContext(patch("builtins.print"))
        self.manage("init", vault=str(self.vault))

    def manage(self, command, **kwargs):
        with owner.locked(self.state):
            owner.manage(self.state, argparse.Namespace(command=command, **kwargs))
        return owner.load(self.config)

    def test_grant_pause_resume(self):
        cfg = self.manage("grant", **self.args)
        self.assertEqual(cfg["authors"], {"1": ["*"], "42": ["voice-match"]})
        self.assertTrue(owner.load(self.state / "deploy.json")["publisher"])
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        paused = self.manage("pause", project="voice-match")
        self.assertFalse(paused["publish"]["projects"]["voice-match"]["enabled"])
        self.assertFalse(paused["authors"]["42"])
        self.assertEqual(self.manage("resume", project="voice-match"), cfg)
        with self.assertRaises(SystemExit):
            self.manage("grant", **self.args)

    def test_standard_inbox_needs_no_address_or_prompt(self):
        path = self.inbox / "speaker" / "listening-inbox" / "voice-match"
        path.mkdir(parents=True, mode=0o700)
        cfg = owner.load(self.config)
        cfg["publish"]["inbox_base"] = str(self.inbox)
        write(self.config, cfg)
        cfg = self.manage("grant", **self.args, custom_inbox=False)
        owner.getpass.getpass.assert_not_called()
        self.assertEqual(cfg["publish"]["projects"]["voice-match"]["inbox"], str(path))

    def test_existing_study_or_broader_role_denied(self):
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
