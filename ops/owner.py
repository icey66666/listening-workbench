"""Operator-only enrollment. Run the trusted installation, never a contributor branch."""

import argparse
from contextlib import contextmanager
import fcntl
import getpass
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
import tempfile
import warnings

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ops import intake, publishing

STATE = Path(__file__).resolve().parents[1]
INIT_BACKUP = ".review-before-init"
load = publishing.load


def need(ok, message):
    if not ok:
        raise SystemExit(message)


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write(path, obj):
    stream = tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf-8")
    temp = Path(stream.name)
    try:
        with stream:
            json.dump(obj, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        temp.replace(path)
        sync_directory(path.parent)
    finally:
        temp.unlink(missing_ok=True)


def initialize(state, cfg, settings, publish):
    # Both services are locked. Preserve the original inode so rollback works even
    # on a full disk. The deployment switch is the commit point for both files.
    review, deploy, backup = state / "review.json", state / "deploy.json", state / INIT_BACKUP
    if backup.exists():
        old = load(backup)
        need(
            "publish" not in old and cfg in (old, old | {"publish": publish}),
            "上次初始化中断，请核对配置后用原参数重试",
        )
        if settings.get("publisher") is True:
            need("publish" in cfg, "请核对两份配置")
            backup.unlink()
            sync_directory(state)
            return
    else:
        need("publish" not in cfg and not settings.get("publisher"), "请勿重复初始化")
        backup.hardlink_to(review)
    try:
        sync_directory(state)
        write(review, cfg | {"publish": publish})
        write(deploy, settings | {"publisher": True})
    except BaseException:
        if load(deploy).get("publisher") is not True:
            if backup.samefile(review):
                backup.unlink()
            else:
                backup.replace(review)
            sync_directory(state)
        raise
    backup.unlink()
    sync_directory(state)


@contextmanager
def locked(state):
    # The same two locks are held by review and deployment while they use the grants.
    with (state / "review-state/lock").open("a") as a, (state / "deploy.lock").open("a") as b:
        for lock in (a, b):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def github_id(login):
    need(re.fullmatch("[a-zA-Z0-9-]{1,39}", login), "请检查 GitHub 用户名")
    data = json.loads(
        subprocess.run(
            ["gh", "api", "--hostname", "github.com", f"users/{login}"],
            capture_output=True,
            check=True,
            text=True,
            timeout=30,
        ).stdout
    )
    need(
        data["type"] == "User"
        and data["login"].lower() == login.lower()
        and type(data["id"]) is int
        and data["id"] > 0,
        "GitHub 账号不匹配",
    )
    return str(data["id"])


def synced(state, repo):
    sha = subprocess.run(
        ["gh", "api", "--hostname", "github.com", f"repos/{repo}/commits/main", "-q", ".sha"],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout.strip()
    return bool(publishing.SHA.fullmatch(sha) and sha == (state / "current").resolve(strict=True).name)


def grant(state, cfg, settings, args, inbox):
    slug = args.project
    source = Path(inbox)
    runtime = Path(settings["runtime"])
    need(publishing.SLUG.fullmatch(slug), "项目名无效")
    need(settings.get("publisher") is True and cfg.get("auto_merge") is True, "请先启用自助发布与自动合并")
    need(
        not (state / "current/evaluations" / slug).exists()
        and slug not in load(runtime / "projects.json")
        and slug not in cfg["publish"]["projects"]
        and all(slug not in names for names in cfg["authors"].values()),
        "项目名已占用，请核对所有权",
    )
    uid = pwd.getpwnam(args.unix).pw_uid
    need(uid not in (0, os.getuid()), "请使用协作者独立的普通系统账号")
    need(source.is_absolute() and str(source) == inbox, "请填写规范的绝对路径")
    with intake.directory(None, intake.parts(inbox[1:]), uid) as directory:
        info = os.fstat(directory)
        need(not info.st_mode & 0o007 and not os.access(source, os.W_OK), "交付目录应只允许服务读取")
    need(synced(state, cfg["repo"]), "请等本次主线版本上线再开通项目")
    author = github_id(args.github)
    rule = dict(
        author=author,
        owner_uid=uid,
        inbox=inbox,
        codes=args.code,
        listener_visible=args.listener,
        enabled=True,
        max_bytes=1 << 30,
    )
    rule["roles"] = publishing.check_codes(runtime, rule)
    names = cfg["authors"].setdefault(author, [])
    need(names != ["*"], "不可将普通项目授权与维护者通配权限混用")
    names.append(slug)
    cfg["publish"]["projects"][slug] = rule
    publishing.authorized(cfg, slug, author)
    print(f"已核对 GitHub ID {author} 与文件所有者 UID {uid}")


def manage(state, args):
    cfg = load(state / "review.json")
    settings = load(state / "deploy.json")
    need(
        cfg["repo"] == settings["repo"]
        and settings["state"] == str(state)
        and cfg["state"] == str(state / "review-state"),
        "实例配置不一致",
    )
    if args.command == "init":
        need(all(v == ["*"] or not v for v in cfg["authors"].values()), "已有旧式授权，先迁移")
        vault = publishing.private(args.vault)
        need(not any(vault.iterdir()) and not vault.is_relative_to(state), "请使用独立的空目录")
        publish = dict(vault=str(vault), projects={})
        if getattr(args, "inbox_base", None):
            base = Path(args.inbox_base)
            need(
                base.is_absolute() and base.resolve(strict=True) == base and base.is_dir(),
                "请核对交付目录根路径",
            )
            publish["inbox_base"] = str(base)
        initialize(state, cfg, settings, publish)
        return
    need(not (state / INIT_BACKUP).exists(), "上次初始化中断，请按原参数重试 init")
    projects = cfg["publish"]["projects"]
    if args.command == "list":
        active = (state / "current").resolve(strict=True).name
        bound = load(state / "bindings" / (active + ".json"))
        print("当前版本", active, "自助项目数", len(projects), "自动合并", cfg.get("auto_merge"))
        for slug, rule in sorted(projects.items()):
            print(
                slug,
                "GitHub ID",
                rule["author"],
                "UID",
                rule["owner_uid"],
                "已启用" if rule["enabled"] else "已暂停投稿",
                bound.get(slug, {}).get("version", "尚未发布"),
            )
        return
    if args.command == "grant":
        base = cfg["publish"].get("inbox_base")
        if base and not args.custom_inbox:
            need(
                re.fullmatch(r"[a-zA-Z0-9_-]+", args.unix) and publishing.SLUG.fullmatch(args.project),
                "请核对账号和项目名",
            )
            inbox = str(Path(base) / args.unix / "listening-inbox" / args.project)
        else:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                inbox = getpass.getpass("请粘贴协作者交付目录绝对路径（输入隐藏）> ")
        grant(state, cfg, settings, args, inbox)
    else:
        rule = projects[args.project]
        names = cfg["authors"][rule["author"]]
        need(names != ["*"], "请核对通配权限")
        rule["enabled"] = args.command == "resume"
        if rule["enabled"]:
            publishing.permissions(Path(settings["runtime"]), rule)
            if args.project not in names:
                names.append(args.project)
        if not rule["enabled"] and args.project in names:
            names.remove(args.project)
    write(state / "review.json", cfg)
    if args.command == "pause":
        print("仅暂停该项目的投稿，已发布任务的访问权限保持不变。")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True, dest="command")
    commands.add_parser("list")
    init = commands.add_parser("init")
    init.add_argument("--vault", required=True)
    init.add_argument("--inbox-base")
    for name in ("pause", "resume"):
        commands.add_parser(name).add_argument("--project", required=True)
    add = commands.add_parser("grant")
    for option in ("project", "github", "unix"):
        add.add_argument("--" + option, required=True)
    add.add_argument("--code", action="append", required=True, help="credential ID, never a passcode")
    add.add_argument("--listener", action="store_true")
    add.add_argument("--custom-inbox", action="store_true")
    args = parser.parse_args()
    try:
        with locked(publishing.private(STATE)):
            manage(STATE, args)
        if args.command != "list":
            print("配置已保存")
    except BlockingIOError:
        parser.exit(1, "审核或发布进行中，请稍后重试。\n")
    except Exception as error:
        parser.exit(1, f"未完成，请核查账号、角色、配置与目录权限。{type(error).__name__}\n")


if __name__ == "__main__":
    main()
