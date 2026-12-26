"""Inspect the actual Git index, not whatever happens to be in the worktree."""

import re
from pathlib import PurePosixPath
import subprocess
import sys

ALLOWED = {
    ".md",
    ".txt",
    ".js",
    ".html",
    ".css",
    ".py",
    ".toml",
    ".yaml",
    ".yml",
    ".json",
    ".service",
    ".timer",
}
TOP = {".gitattributes", ".gitignore", ".editorconfig", ".prettierrc", "Makefile", "LICENSE"}
BLOCKED = {
    "runtime",
    "reports",
    "qa",
    "data",
    "backups",
    "agents.local.md",
    "agent.md",
    "credentials.json",
    "projects.json",
    "datasets.json",
    "seed_tasks.json",
    "gold_pool.json",
    ".env",
}
PATTERNS = [
    rb"/(?:home|Users)/[\w.-]+/",
    rb"/mnt/(?:workspace|nas\d*|data\d*)/",
    rb"\b(?:10\.\d{1,3}|192\.168)\.\d{1,3}\.\d{1,3}\b",
    rb"-----BEGIN (?:OPENSSH |RSA |EC )?PRIVATE KEY-----",
    rb"\b(?:gh[pousr]_|github_pat_|sk-)[A-Za-z0-9_-]{25,}",
    rb"(?i)https?://[^/\s]+:[^/\s]+@",
]


def check():
    failures = []
    files = subprocess.check_output(["git", "ls-files", "-s", "-z"]).split(b"\0")
    for row in filter(None, files):
        header, raw = row.split(b"\t", 1)
        mode, sha, stage = header.split()
        path = PurePosixPath(raw.decode("utf-8"))
        if (
            mode not in (b"100644", b"100755")
            or stage != b"0"
            or (path.suffix not in ALLOWED and str(path) not in TOP)
            or set(x.lower() for x in path.parts) & BLOCKED
            or any(x.startswith(".env") for x in path.parts)
        ):
            failures.append((path, "unexpected file or mode"))
            continue
        data = subprocess.check_output(["git", "cat-file", "blob", sha])
        if len(data) > 1024 * 1024 or b"\0" in data or any(re.search(p, data) for p in PATTERNS):
            failures.append((path, "private path, secret pattern, binary or oversized file"))
    if failures:
        for path, why in failures:
            print(repr(str(path)), why, file=sys.stderr)
        raise SystemExit(1)
    print(f"Checked {len(files) - 1} indexed files")


if __name__ == "__main__":
    check()
