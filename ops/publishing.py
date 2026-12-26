"""Operator-side publication gates. Never execute or import code from a PR."""

import contextlib
import json
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing

from ops import intake
from ops.retention import prune, reserve, directory as private

SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,79}")
SHA = re.compile("[a-f0-9]{40}")


def check(value):
    if not value:
        raise ValueError("Project release authorization or evidence mismatch")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def check_codes(runtime, rule):
    roles = {c["id"]: c["role"] for c in load(runtime / "credentials.json")["codes"]}
    ids = rule["codes"]
    check(isinstance(ids, list) and len(ids) == len(set(ids)))
    expected = {"developer", "annotator"}
    if rule["listener_visible"]:
        expected.add("listener")
    check({roles[k] for k in ids} == expected)
    actual = {k: roles[k] for k in ids}
    check("roles" not in rule or actual == rule["roles"])
    return actual


def permissions(runtime, rule):
    check("roles" in rule)
    check_codes(runtime, rule)
    return {key: rule[key] for key in ("codes", "roles", "listener_visible")}


def configured(settings):
    review = Path(settings["state"]) / "review.json"
    enabled = review.exists() and "publish" in load(review)
    check(settings.get("publisher", False) is enabled)
    return enabled


def restricted(settings, snapshot):
    """Intersect frozen scopes with current permissions, including after rollback."""
    if not configured(settings):
        return snapshot
    state = private(settings["state"])
    policy = load(state / "review.json")["publish"]
    vault = private(policy["vault"])
    runtime = Path(settings["runtime"])
    credentials = {c["id"]: c["role"] for c in load(runtime / "credentials.json")["codes"]}
    manual = load(runtime / "projects.json")
    effective = {}
    for slug, spec in snapshot.items():
        managed = Path(spec["root"]).parent == vault
        if managed:
            private(spec["root"])
        rule = (policy["projects"] if managed else manual).get(slug)
        if not rule:
            continue
        ids = [
            k
            for k in spec["codes"]
            if k in rule["codes"]
            and k in credentials
            and credentials[k]
            == spec.get("roles", credentials).get(k)
            == rule.get("roles", credentials).get(k)
        ]
        if ids:
            active = {
                **spec,
                "codes": ids,
                "listener_visible": bool(spec.get("listener_visible") and rule.get("listener_visible")),
            }
            if "listener_visible" not in spec:
                active.pop("listener_visible")
            if "roles" in spec:
                active["roles"] = {k: credentials[k] for k in ids}
            effective[slug] = active
    return effective


def check_snapshot(settings, release):
    if configured(settings):
        state = private(settings["state"])
        snapshot = load(state / "bindings" / (release.name + ".json"))
        check(snapshot == restricted(settings, snapshot))


def recheck(cfg, record):
    """Do not let a cached copy cross an activation or authorization change."""
    state = private(Path(cfg["state"]).parent)
    settings = load(state / "deploy.json")
    runtime = Path(settings["runtime"])
    slug = record["project"]
    proof = record["publication"]
    spec = proof["spec"]
    check(settings.get("publisher") is True and not (state / "paused").exists())
    check((state / "current").resolve(strict=True).name == record["base"])
    check(slug not in load(runtime / "projects.json"))
    check(
        proof["replace_version"]
        == load(state / "bindings" / (record["base"] + ".json")).get(slug, {}).get("version")
    )
    check(private(spec["root"]).parent == private(cfg["publish"]["vault"]))
    allowed = permissions(runtime, authorized(cfg, slug, record["uid"]))
    check(all(spec[key] == value for key, value in allowed.items()))
    check_version(runtime, slug, spec["version"])


def authorized(cfg, slug, uid):
    rule = cfg["publish"]["projects"][slug]
    check(SLUG.fullmatch(slug) and rule["enabled"] is True and rule["author"] == uid)
    check(slug in cfg["authors"][uid] or cfg["authors"][uid] == ["*"])
    check(type(rule["max_bytes"]) is int and 0 < rule["max_bytes"] <= 8 << 30)
    return rule


def project_files(record, directory, git):
    """Read only the four possible regular blobs at the exact reviewed head."""
    slug, head = record["project"], record["head"]
    number = record["pr"]
    git("init", "--quiet", "--initial-branch=main")
    git(
        "fetch",
        "--quiet",
        "--no-tags",
        "--depth=1",
        "--no-recurse-submodules",
        "https://github.com/" + record["repo"] + ".git",
        f"refs/pull/{number}/head",
    )
    check(git("rev-parse", "FETCH_HEAD").decode().strip() == head)
    prefix = "evaluations/" + slug + "/"
    folder = directory / prefix
    folder.mkdir(parents=True)
    for line in git("ls-tree", "-z", head, "--", prefix).split(b"\0"):
        if not line:
            continue
        metadata, name = line.decode().split("\t", 1)
        mode, kind, oid = metadata.split()
        check(mode == "100644" and kind == "blob" and SHA.fullmatch(oid))
        check(name in {prefix + n for n in ("task.json", "page.html", "page.js", "style.css")})
        check(int(git("cat-file", "-s", oid)) <= 512 << 10)
        (directory / name).write_bytes(git("cat-file", "blob", oid))
    return git("rev-parse", head + "^{tree}").decode().strip()


def check_version(runtime, slug, version, *, replay=None, required=False):
    db = runtime / "workbench.sqlite3"
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        row = conn.execute(
            "SELECT fingerprint FROM project_versions WHERE project=? AND version=?", (slug, version)
        ).fetchone()
        if row is None:
            check(not required)
        else:
            check(replay is not None and row[0] == replay)


def validate(trusted, pages, slug, spec, count):
    # Use the already deployed loader in an isolated interpreter, even for custom
    # templates. The untrusted directory is only an argument to its data reader.
    script = """
import json, sys, resource
from pathlib import Path
resource.setrlimit(resource.RLIMIT_AS, (1536 << 20, 1536 << 20))
resource.setrlimit(resource.RLIMIT_CPU, (120, 120))
sys.path.insert(0, sys.argv[1])
from core.projects import load_project
p = load_project(Path(sys.argv[2]), sys.argv[3], json.load(sys.stdin))
if p['renderer'] not in ('standard','custom') or len(p['items']) != int(sys.argv[4]):
    sys.exit(2)
if any('steps' in item and item['steps'] != p['task']['steps'] for item in p['items']):
    sys.exit(3)
print(p['fingerprint'])
"""
    result = subprocess.run(
        [sys.executable, "-IB", "-c", script, trusted, pages, slug, str(count)],
        input=json.dumps(spec),
        capture_output=True,
        text=True,
        timeout=240,
        env={},
    )
    check(result.returncode == 0 and re.fullmatch("[0-9a-f]{64}", result.stdout.strip()))
    return result.stdout.strip()


def prepare(cfg, record, git):
    """Freeze the request only after CI, review, author and branch checks."""
    slug = record["project"]
    check(record["repo"] == cfg["repo"])
    rule = authorized(cfg, slug, record["uid"])
    state = private(Path(cfg["state"]).parent)
    settings = load(state / "deploy.json")
    check(
        settings.get("publisher") is True
        and settings["repo"] == cfg["repo"]
        and settings["state"] == str(state)
    )
    runtime = Path(settings["runtime"])
    access = permissions(runtime, rule)
    check(slug not in load(runtime / "projects.json"))
    vault = private(cfg["publish"]["vault"])
    current = (state / "current").resolve(strict=True)
    check(not (state / "paused").exists())
    check(shutil.disk_usage(vault).free > rule["max_bytes"] + (2 << 30))
    reserve(cfg, rule["max_bytes"])
    path = vault / ("wbtemp-" + secrets.token_hex(16))
    path.mkdir(mode=0o700)
    try:
        data = intake.freeze(
            inbox=rule["inbox"],
            owner_uid=rule["owner_uid"],
            project=slug,
            pr=record["pr"],
            head=record["head"],
            destination=path / "data",
            max_bytes=rule["max_bytes"],
        )
        previous = load(state / "bindings" / (record["base"] + ".json")).get(slug, {})
        check(data.get("replace_version") == previous.get("version"))
        check_version(runtime, slug, data["version"])
        pages = path / "pages"
        pages.mkdir()
        with contextlib.chdir(pages):
            tree = project_files(record, pages, git)
        spec = dict(
            root=data["root"],
            **access,
            version=data["version"],
        )
        fingerprint = validate(current, pages, slug, spec, data["count"])
        destination = vault / ("wbpack-" + secrets.token_hex(16))
        (path / "data").rename(destination)
        spec["root"] = str(destination)
        return dict(
            tree=tree,
            spec=spec,
            rule=rule,
            count=data["count"],
            fingerprint=fingerprint,
            replace_version=data.get("replace_version"),
        )
    finally:
        shutil.rmtree(path)


def receipt(cfg, slug, commit, git, read_pr):
    """Resolve a squash by its exact parent and full tree, never by its title."""
    parent = git("show", "-s", "--format=%P", commit)
    tree = git("rev-parse", commit + "^{tree}")
    check(SHA.fullmatch(parent) and SHA.fullmatch(tree))
    for path in private(cfg["state"]).glob(f"*-{parent}-*.json"):
        record = load(path)
        proof = record.get("publication")
        if (
            not proof
            or record["project"] != slug
            or record["stage"] not in ("merged", "merge-requested")
            or proof["tree"] != tree
            or record["base"] != parent
            or record["repo"] != cfg["repo"]
        ):
            continue
        if record["stage"] == "merged":
            if record.get("merge_sha") != commit:
                continue
        else:
            # The API may have accepted the squash just before an outage.
            pr = read_pr(record["pr"])
            if not (
                pr["merged"]
                and pr["merge_commit_sha"] == commit
                and pr["head"]["sha"] == record["head"]
                and pr["base"]["ref"] == "main"
                and pr["base"]["repo"]["full_name"] == cfg["repo"]
                and str(pr["user"]["id"]) == record["uid"]
            ):
                continue
        check(authorized(cfg, slug, record["uid"]) == proof["rule"])
        return proof
    raise ValueError("Waiting for exact PR publication evidence")


def compose(settings, git, current, sha, release, read_pr):
    """Merge manual projects with previously deployed and newly reviewed bindings."""
    state = private(settings["state"])
    cfg = load(state / "review.json")
    check(cfg["repo"] == settings["repo"] and Path(cfg["state"]) == state / "review-state")
    runtime = Path(settings["runtime"])
    manual = load(runtime / "projects.json")
    previous = load(state / "bindings" / (current + ".json"))
    projects = cfg["publish"]["projects"]
    vault = private(cfg["publish"]["vault"])
    check(isinstance(manual, dict) and not manual.keys() & projects.keys())
    for slug, spec in previous.items():
        if Path(spec["root"]).parent == vault:
            check(slug in projects)
            manual[slug] = spec
    for slug in projects:
        check(SLUG.fullmatch(slug))
        directory = "evaluations/" + slug + "/"
        commit = git("log", "--first-parent", "--format=%H", current + ".." + sha, "--", directory)
        if not commit:
            continue
        latest, *older = commit.splitlines()
        check(all(SHA.fullmatch(c) for c in [latest, *older]))
        # After rollback, allow crossing earlier versions only when the database
        # confirms the exact frozen releases were already activated.
        for prior in older:
            proof = receipt(cfg, slug, prior, git, read_pr)
            check_version(runtime, slug, proof["spec"]["version"], replay=proof["fingerprint"], required=True)
        evidence = receipt(cfg, slug, latest, git, read_pr)
        spec = evidence["spec"]
        check(private(spec["root"]).parent == vault)
        check_version(runtime, slug, spec["version"], replay=evidence["fingerprint"])
        check(all(spec[key] == value for key, value in permissions(runtime, projects[slug]).items()))
        check(
            validate((state / "current").resolve(strict=True), release, slug, spec, evidence["count"])
            == evidence["fingerprint"]
        )
        manual[slug] = spec
    return restricted(settings, manual)
