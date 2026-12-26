"""Bound operator-owned staging copies. The caller holds the review lock."""

from contextlib import contextmanager
import fcntl
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import time

from ops.intake import unique, stable, TRAVERSE, FLAGS

DAY = 86400
LIMIT = 8 << 30
PACK = re.compile(r"wbpack-[a-f0-9]{32}")
TEMP = re.compile(r"wbtemp-[a-f0-9]{32}")
RECORD = re.compile(r"[1-9][0-9]*-[a-f0-9]{40}-[a-f0-9]{40}\.json")
ERRORS = (OSError, RuntimeError, ValueError, TypeError, KeyError, OverflowError)


def require(valid):
    if not valid:
        raise ValueError("Uncertain private copy inventory")


@contextmanager
def opened(path):
    p = Path(path)
    require(p.anchor == "/" and ".." not in p.parts and p.name)
    fd = os.open("/", TRAVERSE)
    try:
        for i, name in enumerate(p.parts[1:]):
            last = i == len(p.parts) - 2
            new = os.open(name, FLAGS | os.O_DIRECTORY if last else TRAVERSE, dir_fd=fd)
            os.close(fd)
            fd = new
            st = os.fstat(fd)
            require(stat.S_ISDIR(st.st_mode) and st.st_uid in (0, os.getuid()))
            require(not st.st_mode & 0o022 or (st.st_uid == 0 and st.st_mode & stat.S_ISVTX))
        require(st.st_uid == os.getuid() and not st.st_mode & 0o077)
        yield fd
    finally:
        os.close(fd)


def directory(path):
    with opened(path):
        return Path(path)


# Operator JSON records are metadata only. Accept up to 8 MiB each, far
# above the two bounded review reports. Fail closed for larger legacy files.
MAX_RECORD = 8 << 20


def records(path):
    """Callers serialize writers. Check for unexpected changes during enumeration."""
    with opened(path) as fd:
        directory_before = os.fstat(fd)
        files = {}

        for name in os.listdir(fd):
            if not name.endswith(".json"):
                continue
            st = os.stat(name, dir_fd=fd, follow_symlinks=False)
            require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1)
            with os.fdopen(os.open(name, FLAGS, dir_fd=fd), "rb") as stream:
                before = os.fstat(stream.fileno())
                require(stable(st, before) and before.st_uid == os.getuid() and not before.st_mode & 0o022)
                require(0 < before.st_size <= MAX_RECORD)
                content = stream.read(before.st_size + 1)
                require(len(content) == before.st_size)
                value = json.loads(content, object_pairs_hook=unique)
                require(isinstance(value, dict) and stable(st, os.fstat(stream.fileno())))
                require(stable(st, os.stat(name, dir_fd=fd, follow_symlinks=False)))
            files[name] = st
            yield name, st.st_mtime, value
        require(set(files) == {n for n in os.listdir(fd) if n.endswith(".json")})
        for name, st in files.items():
            require(stable(st, os.stat(name, dir_fd=fd, follow_symlinks=False)))
        require(stable(directory_before, os.fstat(fd)) and stable(directory_before, Path(path).lstat()))


def reference(spec):
    p = Path(spec["root"])
    require(p.is_absolute())
    return p.resolve()


def inventory(cfg):
    state = directory(cfg["state"])
    vault = directory(cfg["publish"]["vault"])
    final = set()
    for _, _, snapshot in records(state.parent / "bindings"):
        for spec in snapshot.values():
            root = reference(spec)
            if root.is_relative_to(vault):
                require(root.parent == vault)
                final.add(root)
    keep_until = {}
    for name, modified, record in records(state):
        require(RECORD.fullmatch(name))
        if "publication" not in record:
            continue
        root = reference(record["publication"]["spec"])
        require(root.parent == vault and PACK.fullmatch(root.name))
        stage = record["stage"]
        # In-flight merge requests and unknown states must never expire automatically.
        deadline = math.inf
        if stage == "merged":
            final.add(root)
        elif stage in ("expired", "merge-refused") and not record.get("merge_sha"):
            deadline = modified + DAY
        elif stage == "pending-checks" and not record.get("merge_sha"):
            started = record["created"]
            require(type(started) in (float, int) and math.isfinite(started) and started > 0)
            deadline = max(started + DAY, modified) + DAY
        keep_until[root] = max(deadline, keep_until.get(root, 0))
    for root in vault.iterdir():
        if (PACK.fullmatch(root.name) or TEMP.fullmatch(root.name)) and root not in final:
            directory(root)
            if TEMP.fullmatch(root.name):
                require(stat.S_IMODE(root.lstat().st_mode) == 0o700)
            yield root, max(keep_until.get(root, 0), root.stat().st_mtime + DAY)


def size(vault, root):
    """Read an immutable operator copy while its writer is excluded by the caller."""
    require(root.parent == directory(vault) and (TEMP.fullmatch(root.name) or PACK.fullmatch(root.name)))
    with opened(root) as fd:
        st = os.fstat(fd)
        total, entries = _size(fd, st.st_dev, bool(TEMP.fullmatch(root.name)), True)
        require((total, entries) == _size(fd, st.st_dev, bool(TEMP.fullmatch(root.name)), True))
        require(stable(st, root.lstat()))
        return total


def _size(fd, device, temporary, top):
    total = 0
    before = os.fstat(fd)
    entries = {}
    for name in os.listdir(fd):
        st = os.stat(name, dir_fd=fd, follow_symlinks=False)
        require(st.st_uid == os.getuid() and not st.st_mode & 0o022 and st.st_dev == device)
        entries[name] = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        if stat.S_ISDIR(st.st_mode):
            child = os.open(name, FLAGS | os.O_DIRECTORY, dir_fd=fd)
            try:
                require(stable(st, os.fstat(child)))
                child_total, sub = _size(child, device, temporary, False)
                total += child_total
                entries[name] += (sub,)
            finally:
                os.close(child)
        else:
            require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1)
            require(temporary or top and name == "manifest.jsonl" or name.lower().endswith(".wav"))
            total += st.st_size
            require(stable(st, os.stat(name, dir_fd=fd, follow_symlinks=False)))
    require(stable(before, os.fstat(fd)))
    return total, entries


def check_capacity(cfg, max_bytes):
    """Read-only estimate. No reservations. Any writer must lock across checks and writes."""
    try:
        require(type(max_bytes) is int and 0 < max_bytes <= LIMIT)
        for root, _ in inventory(cfg):
            max_bytes += size(directory(cfg["publish"]["vault"]), root)
            require(max_bytes <= LIMIT)
    except ERRORS:
        raise ValueError("Private staging quota or inventory check failed") from None


MARK = "user.listening_workbench"


def marker(root):
    st = root.lstat()
    return f"{st.st_dev}:{st.st_ino}:{root.name}".encode("ascii")


def claim(root):
    # Set only on a just-created, operator-owned directory. A matching name
    # alone must never grant us permission to remove someone else's files.
    directory(root)
    os.setxattr(root, MARK, marker(root), os.XATTR_CREATE, follow_symlinks=False)


def owned(root):
    try:
        return os.getxattr(root, MARK, follow_symlinks=False) == marker(root)
    except OSError:
        return False


def prune(cfg):
    if not cfg.get("publish") or not shutil.rmtree.avoids_symlink_attacks:
        return
    try:
        # Freeze the snapshot list while making deletion decisions. Never delay a release.
        state = directory(cfg["state"])
        with (state.parent / "deploy.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            now = time.time()
            due = [root for root, deadline in inventory(cfg) if now > deadline and owned(root)]
            for root in due:
                if PACK.fullmatch(root.name):
                    require(stat.S_ISREG((root / "manifest.jsonl").lstat().st_mode))
                size(directory(cfg["publish"]["vault"]), root)
            for root in due:
                shutil.rmtree(root)
    except ERRORS:
        return
