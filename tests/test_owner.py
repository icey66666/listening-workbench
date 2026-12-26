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
        self.addCleanup(os.umask, os.umask(0o077))
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = root / "operator"
        self.inbox = root / "inbox"
        self.vault = root / "vault"
        self.config = self.state / "review.json"
        runtime = root / "runtime"
        for path in [self.state, runtime, self.vault, self.inbox, self.state / "review-state"]:
            path.mkdir(mode=0o700)
        release = self.state / "releases" / ("a" * 40)
        release.mkdir(parents=True)
        (self.state / "current").symlink_to(release)
        self.snapshot = self.state / "bindings" / (release.name + ".json")
        self.snapshot.parent.mkdir(mode=0o700)
        self.manual = runtime / "projects.json"
        manual = {"manual": dict(root=str(root / "legacy"), codes=["a", "b"], version="v1")}
        write(self.snapshot, manual)
        write(self.manual, manual)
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
        # In this fixture both synthetic accounts share the runner UID.
        original = owner.intake.directory
        self.enterContext(
            patch.object(
                owner.intake, "directory", lambda parent, names, uid: original(parent, names, os.getuid())
            )
        )
        self.enterContext(patch.object(os, "access", return_value=False))
        self.output = self.enterContext(patch("builtins.print"))

    def initialize(self):
        return self.manage("init", vault=str(self.vault), confirm_current_roles=self.snapshot.stem)

    def manage(self, command, **kwargs):
        with owner.locked(self.state):
            owner.manage(self.state, argparse.Namespace(command=command, **kwargs))
        return owner.load(self.config)

    def test_unverified_legacy_grants_are_never_reconstructed(self):
        historical = self.snapshot.with_name("b" * 40 + ".json")
        write(historical, owner.load(self.manual))
        write(
            self.manual.parent / "credentials.json",
            {"codes": [dict(id="a", role="annotator"), dict(id="b", role="developer")]},
        )
        for value in (None, historical.stem):
            with self.assertRaises(SystemExit):
                self.manage("init", vault=str(self.vault), confirm_current_roles=value)
        self.initialize()
        cfg = owner.load(self.state / "deploy.json")
        with self.assertRaises(ValueError):
            owner.publishing.check_snapshot(cfg, self.state / historical.stem)

    def test_roles_frozen_for_pre_migration_rollback(self):
        self.initialize()
        cfg = owner.load(self.state / "deploy.json")
        release = (self.state / "current").resolve()
        self.assertIn("manual", owner.publishing.check_snapshot(cfg, release))
        write(
            self.manual.parent / "credentials.json",
            {"codes": [dict(id="a", role="annotator"), dict(id="b", role="developer")]},
        )
        self.assertEqual(owner.publishing.check_snapshot(cfg, release), {})
        self.assertEqual(owner.load(self.snapshot), owner.load(self.manual))

    def test_empty_legacy_install_creates_private_mapping(self):
        self.manual.unlink()
        write(self.snapshot, {})
        self.initialize()
        self.assertEqual(owner.load(self.manual), {})
        self.assertEqual(self.manual.stat().st_mode & 0o777, 0o600)
        self.manage("grant", **self.args)

    def test_missing_or_invalid_manual_data_never_replaces_live_projects(self):
        original = self.snapshot.read_bytes()
        self.manual.unlink()
        with self.assertRaises(SystemExit):
            self.initialize()
        self.assertFalse(self.manual.exists())
        for raw in (b"{}", b"[]", b"bad", b'{"manual": {}, "manual": {}}'):
            self.manual.write_bytes(raw)
            with self.subTest(raw=raw), self.assertRaises((SystemExit, ValueError)):
                self.initialize()
            self.assertEqual(self.manual.read_bytes(), raw)
            self.assertEqual(self.snapshot.read_bytes(), original)
        for malformed in ([1], {"manual": {}}, {"manual": dict(root="relative", codes=["a"], version="v1")}):
            write(self.manual, malformed)
            write(self.snapshot, malformed)
            with self.assertRaises(SystemExit):
                self.initialize()
        self.assertNotIn("publish", owner.load(self.config))
        self.assertNotIn("publisher", owner.load(self.state / "deploy.json"))

    def test_empty_mapping_does_not_overwrite_concurrent_writer(self):
        self.manual.unlink()
        valid = self.snapshot.read_bytes()
        write(self.snapshot, {})
        link = Path.hardlink_to

        def concurrent_write(target, source):
            if target == self.manual:
                target.write_bytes(valid)
            link(target, source)

        with patch.object(Path, "hardlink_to", concurrent_write), self.assertRaises(FileExistsError):
            self.initialize()
        self.assertEqual(self.manual.read_bytes(), valid)
        self.assertNotIn("publish", owner.load(self.config))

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

    def test_grant_rejects_plain_group_permissions(self):
        before = self.initialize()
        self.inbox.chmod(0o750)
        with self.assertRaises(ValueError):
            self.manage("grant", **self.args)
        self.assertEqual(owner.load(self.config), before)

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

    def test_retired_name_or_uncertain_history_blocks_enrollment(self):
        before = self.initialize()
        history = self.snapshot.with_name("b" * 40 + ".json")
        for entry in ({"voice-match": owner.load(self.manual)["manual"]}, {"bad": {}}, []):
            write(history, entry)
            with self.assertRaises(SystemExit):
                self.manage("grant", **self.args)
        history.write_text("{")
        with self.assertRaises(ValueError):
            self.manage("grant", **self.args)
        self.snapshot.parent.rename(self.state / "missing")
        with self.assertRaises(OSError):
            self.manage("grant", **self.args)
        self.assertEqual(owner.load(self.config), before)
