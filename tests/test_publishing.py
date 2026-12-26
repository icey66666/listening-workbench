"""Private publication from a local PR ref through real Git and the trusted loader."""

from contextlib import closing
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from audit import gate
from core.projects import load_project
from ops import publishing
from run import lines, sample, write
from scripts import submit_project

TRUSTED = Path(__file__).resolve().parents[1]
REPO = "example/workbench"


class PublishingTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch.dict(
                os.environ,
                GIT_ALLOW_PROTOCOL="file",
                GIT_CONFIG_GLOBAL=os.devnull,
                GIT_CONFIG_NOSYSTEM="1",
                GIT_TERMINAL_PROMPT="0",
            )
        )
        self.enterContext(patch.object(publishing.shutil, "disk_usage")).return_value.free = 10 << 30
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.code, self.inbox, self.state = root / "source", root / "drop", root / "operator"
        vault, runtime = root / "vault", root / "runtime"
        self.records, self.snapshots = self.state / "review-state", self.state / "bindings"
        for path in (self.code, self.inbox, self.state, self.records, self.snapshots, vault, runtime):
            path.mkdir(mode=0o700)
        (self.state / "current").symlink_to(TRUSTED)
        self.enterContext(patch.object(submit_project, "ROOT", self.code))
        self.git("init", "-q", "-b", "main")
        self.git("commit", "--allow-empty", "-qm", "Base")
        self.base = self.git("rev-parse", "HEAD")
        self.settings = dict(state=str(self.state), repo=REPO, runtime=str(runtime), publisher=True)
        write(self.state / "deploy.json", self.settings)
        grants = {}
        for uid, slug in (("11", "first"), ("22", "second")):
            (self.inbox / slug).mkdir(mode=0o700)
            grants[slug] = dict(
                enabled=True,
                author=uid,
                inbox=str(self.inbox / slug),
                owner_uid=os.getuid(),
                max_bytes=1 << 20,
                codes=["dev", "rate"],
                roles={"dev": "developer", "rate": "annotator"},
                listener_visible=False,
            )
        self.cfg = dict(
            repo=REPO,
            state=str(self.records),
            authors={"11": ["first"], "22": ["second"]},
            publish=dict(vault=str(vault), projects=grants),
        )
        write(self.state / "review.json", self.cfg)
        write(
            runtime / "credentials.json",
            dict(codes=[dict(id="dev", role="developer"), dict(id="rate", role="annotator")]),
        )
        self.manual = {"manual": {"root": str(root / "legacy")}}
        write(runtime / "projects.json", self.manual)
        self.snapshot(self.base, self.manual)
        with closing(sqlite3.connect(runtime / "workbench.sqlite3")) as db:
            db.execute("CREATE TABLE project_versions(project TEXT, version TEXT)")

    def git(self, *args):
        return subprocess.check_output(
            [
                "git",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                *args,
            ],
            cwd=self.code,
            text=True,
        ).strip()

    def fetch(self, *args):
        # Redirect only the upstream transport. All checked objects come from real local refs.
        url = f"https://github.com/{REPO}.git"
        return gate.git(*(self.code.as_uri() if x == url else x for x in args))

    def request(self, slug="first", number=12):
        base = self.git("rev-parse", "HEAD")
        page = self.code / "evaluations" / slug
        page.mkdir(parents=True)
        (page / "task.json").write_bytes((TRUSTED / "evaluations/single/task.json").read_bytes())
        self.git("add", "evaluations")
        self.git("commit", "-qm", "Proposed page")
        head = self.git("rev-parse", "HEAD")
        self.git("update-ref", f"refs/pull/{number}/head", head)
        data = self.inbox / slug / "batch"
        data.mkdir(mode=0o700)
        sample(data / "a.wav", 440)
        lines(data / "manifest.jsonl", [dict(id="q", tracks=[dict(id="t", role="target", path="a.wav")])])
        for p in data.iterdir():
            p.chmod(0o600)
        with patch("builtins.print"):
            submit_project.submit(slug, number, data.parent, data, "v1")
        return dict(
            pr=number,
            project=slug,
            uid=self.cfg["publish"]["projects"][slug]["author"],
            repo=REPO,
            head=head,
            base=base,
        )

    def merge(self, record):
        proof = publishing.prepare(self.cfg, record, self.fetch)
        self.git("commit", "--amend", "-qm", "Arbitrary squash message")
        commit = self.git("rev-parse", "HEAD")
        path = self.records / "{pr}-{base}-{head}.json".format(**record)
        write(path, dict(record, publication=proof, stage="merged", merge_sha=commit))
        return path

    def snapshot(self, commit, mapping):
        write(self.snapshots / (commit + ".json"), mapping)

    def compose(self, current=None, read_pr=None):
        return publishing.compose(
            self.settings,
            self.git,
            current or self.base,
            self.git("rev-parse", "HEAD"),
            self.code,
            read_pr or self.fail,
        )

    def test_independent_publications_and_future_releases_keep_private_copies(self):
        self.merge(self.request())
        (self.inbox / "first/batch/a.wav").write_bytes(b"replaced")
        self.merge(self.request("second", 13))
        bindings = self.compose()
        self.assertEqual(set(bindings), {"manual", "first", "second"})
        self.assertEqual(bindings["manual"], self.manual["manual"])
        self.assertNotEqual(bindings["first"]["root"], bindings["second"]["root"])
        self.assertEqual(len(load_project(self.code, "first", bindings["first"])["items"]), 1)
        current = self.git("rev-parse", "HEAD")
        self.snapshot(current, bindings)
        (self.code / "README.md").write_text("Documentation")
        self.git("add", "README.md")
        self.git("commit", "-qm", "Documentation")
        self.assertEqual(self.compose(current), bindings)

    def test_changed_ref_or_author_is_rejected_before_freezing(self):
        record = self.request()
        with self.assertRaises(ValueError):
            publishing.prepare(self.cfg, dict(record, uid="22"), self.fetch)
        with self.assertRaises(ValueError):
            publishing.prepare(self.cfg, dict(record, repo="other/workbench"), self.fetch)
        self.git("update-ref", "refs/pull/12/head", self.base)
        with self.assertRaises(ValueError):
            publishing.prepare(self.cfg, record, self.fetch)
        self.assertFalse(list(Path(self.cfg["publish"]["vault"]).iterdir()))

    def test_previous_version_must_not_be_reused(self):
        record = self.request()
        with closing(sqlite3.connect(Path(self.settings["runtime"]) / "workbench.sqlite3")) as db:
            db.execute("INSERT INTO project_versions VALUES('first', 'v1')")
            db.commit()
        with self.assertRaises(ValueError):
            publishing.prepare(self.cfg, record, self.fetch)
        self.assertFalse(list(Path(self.cfg["publish"]["vault"]).iterdir()))

    def test_receipt_requires_verified_origin_tree_and_current_grant(self):
        path = self.merge(self.request())
        evidence = publishing.load(path)
        write(path, dict(evidence, publication=dict(evidence["publication"], tree="0" * 40)))
        with self.assertRaises(ValueError):
            self.compose()
        write(path, dict(evidence, merge_sha=evidence["head"]))
        with self.assertRaises(ValueError):
            self.compose()
        write(path, dict(evidence, stage="merge-requested"))
        pr = dict(
            merged=True,
            merge_commit_sha=evidence["merge_sha"],
            head=dict(sha=evidence["head"]),
            base=dict(ref="main", repo=dict(full_name=REPO)),
            user=dict(id=11),
        )
        with self.assertRaises(ValueError):
            self.compose(read_pr=lambda n: dict(pr, user=dict(id=22)))
        self.assertIn("first", self.compose(read_pr=lambda n: pr))
        write(path, evidence)
        self.cfg["publish"]["projects"]["first"]["enabled"] = False
        write(self.state / "review.json", self.cfg)
        with self.assertRaises(ValueError):
            self.compose()

    def test_roles_are_pinned_and_rollback_cannot_widen_access(self):
        runtime = Path(self.settings["runtime"])
        creds = runtime / "credentials.json"
        stored = publishing.load(creds)
        stored["codes"].extend([dict(id="observer", role="listener"), dict(id="other", role="developer")])
        write(creds, stored)
        rule = self.cfg["publish"]["projects"]["first"]
        rule["roles"].update(observer="listener", other="developer")
        rule["codes"].extend(["observer", "other"])
        rule["listener_visible"] = True
        write(self.state / "review.json", self.cfg)
        self.merge(self.request())
        current = self.git("rev-parse", "HEAD")
        old = self.compose()
        self.snapshot(current, old)
        publishing.check_snapshot(self.settings, self.state / current)
        swapped = publishing.load(creds)
        swapped["codes"][0]["role"], swapped["codes"][1]["role"] = "annotator", "developer"
        write(creds, swapped)
        with self.assertRaises(ValueError):
            self.compose()
        write(creds, stored)
        rule.update(
            codes=["dev", "rate"], roles=dict(dev="developer", rate="annotator"), listener_visible=False
        )
        write(self.state / "review.json", self.cfg)
        with self.assertRaises(ValueError):
            publishing.check_snapshot(self.settings, self.state / current)
        self.git("commit", "--allow-empty", "-qm", "Later")
        updated = self.compose(current)["first"]
        self.assertEqual(updated["codes"], ["dev", "rate"])
        self.assertFalse(updated["listener_visible"])
        self.assertEqual(updated["root"], old["first"]["root"])

    def test_cached_versions_rechecked_and_multiple_unpublished_batches_refused(self):
        path = self.merge(self.request())
        record = publishing.load(path)
        ref = self.state / self.base
        ref.mkdir()
        (self.state / "current").unlink()
        (self.state / "current").symlink_to(ref)
        publishing.recheck(self.cfg, record)
        with closing(sqlite3.connect(Path(self.settings["runtime"]) / "workbench.sqlite3")) as db:
            db.execute("INSERT INTO project_versions VALUES('first','v1')")
            db.commit()
        with self.assertRaises(ValueError):
            publishing.recheck(self.cfg, record)
        with self.assertRaises(ValueError):
            self.compose()
        with closing(sqlite3.connect(Path(self.settings["runtime"]) / "workbench.sqlite3")) as db:
            db.execute("DELETE FROM project_versions")
            db.commit()
        page = self.code / "evaluations/first/task.json"
        page.write_text(page.read_text() + "\n")
        self.git("commit", "-am", "Different release", "-q")
        with self.assertRaises(ValueError):
            self.compose()

    def test_private_manifest_may_not_supersede_reviewed_rules(self):
        record = self.request()
        manifest = self.inbox / "first/batch/manifest.jsonl"
        row = publishing.load(manifest)
        row["steps"] = [dict(listen=[], fields=[dict(id="other", kind="text", label="Other")])]
        lines(manifest, [row])
        with self.assertRaises(submit_project.RequestError):
            submit_project.submit("first", 12, manifest.parent.parent, manifest.parent, "v1")
        spec = dict(root=str(manifest.parent), codes=["dev"], version="v1")
        with self.assertRaises(ValueError):
            publishing.validate(TRUSTED, self.code, "first", spec, 1)
