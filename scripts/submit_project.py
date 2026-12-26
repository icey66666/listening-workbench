"""Prepare a private request for the checked-out project. No network or Git writes."""

import argparse
import getpass
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import warnings

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

from core.contract import identifier
from core.projects import SLUG, load_project, read_beneath
from ops.intake import parts, unique


class RequestError(ValueError):
    """Only fixed messages may be shown to the contributor."""


def require(ok, message):
    if not ok:
        raise RequestError(message)


def checked_head(project):
    def git(*args):
        return subprocess.check_output(
            ["git", "--no-optional-locks", *args], cwd=ROOT, stderr=subprocess.PIPE, timeout=30
        )

    head = git("rev-parse", "HEAD").decode().strip()
    path = f"evaluations/{project}"
    changed = "请先提交并推送项目文件，确认当前分支与 PR 的最新提交一致。"
    require(re.fullmatch("[a-f0-9]{40}", head) and not git("status", "--porcelain", "--", path), changed)
    # Compare blobs too. Git status can omit ignored files or files marked assume-unchanged.
    names = {"task.json", "page.html", "style.css", "page.js"}
    tracked = {}
    for entry in git("ls-tree", "-rz", head, "--", path).split(b"\0"):
        if entry:
            meta, name = entry.decode().split("\t", 1)
            mode, kind, oid = meta.split()
            require(
                mode == "100644" and kind == "blob" and name in {f"{path}/{n}" for n in names},
                "请仅提交 task.json 及可选的 page.html、page.js 和 style.css 普通文件。",
            )
            tracked[name] = oid
    task = f"{path}/task.json"
    require(task in tracked, changed)
    for name in names:
        key = f"{path}/{name}"
        if key in tracked or (ROOT / key).exists():
            require(
                key in tracked
                and int(git("cat-file", "-s", tracked[key])) <= 512 << 10
                and git("cat-file", "blob", tracked[key]) == read_beneath(ROOT, key, 512 << 10),
                changed,
            )
    return head


def private_path(path, directory=False):
    info = path.lstat()
    require(
        info.st_uid == os.getuid() and not info.st_mode & 0o027,
        "请核对文件所有者及权限。目录使用 0750，文件使用 0640 或更严格的权限。",
    )
    if directory:
        require(stat.S_ISDIR(info.st_mode) and not (path / ".git").exists(), "请使用仓库外的真实目录。")
    else:
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "只允许无硬链接的普通文件。")


def relative_path(root, name, *, audio=False):
    names = parts(name)
    if audio:
        require(name.lower().endswith(".wav"), "音轨文件扩展名必须为 .wav。")
    for i, part in enumerate(names):
        root = root / part
        private_path(root, directory=not audio or i < len(names) - 1)


def publish(inbox, request):
    name = f"PR-{request['pr']}-{request['head']}.json"
    raw = json.dumps(request, ensure_ascii=False).encode()
    require(len(raw) <= 8192, "申请过大，请缩短数据目录名称。")
    # The default ACL on the shared directory is inherited at creation. Publish
    # the finished file with a no-replace link, even if two submissions race.
    with tempfile.NamedTemporaryFile(dir=inbox) as temp:
        temp.write(raw)
        temp.flush()
        os.fchmod(temp.fileno(), 0o640)
        try:
            os.link(temp.name, inbox / name)
        except FileExistsError:
            private_path(inbox / name)
            require(
                read_beneath(inbox, name, 8192) == raw,
                "已有不同申请。请确认版本，更新 PR 提交后重新登记。",
            )


def submit(project, pr, inbox, data, version, replace_version=None):
    require(SLUG.fullmatch(project) and 0 < pr and identifier(version), "请核对项目名、PR 编号和版本。")
    if replace_version is not None:
        require(
            identifier(replace_version) and replace_version != version, "请核对旧版本号，新旧版本不能相同。"
        )
    head = checked_head(project)
    require(
        all(p.is_absolute() and p.resolve(strict=True) == p for p in (inbox, data))
        and data != inbox
        and data.is_relative_to(inbox),
        "请填写交付目录和其下数据子目录的绝对路径，不使用软链接。",
    )
    require(not any((p / ".git").exists() for p in inbox.parents), "请将私有目录放在仓库外。")
    parts(str(inbox)[1:])
    private_path(inbox, directory=True)
    folder = data.relative_to(inbox).as_posix()
    relative_path(inbox, folder)
    private_path(data / "manifest.jsonl")
    manifest = read_beneath(data, "manifest.jsonl", 64 << 20)
    count = total = 0
    for row in io.BytesIO(manifest):
        if row.strip():
            require(len(row) <= 1 << 20, "题单每行最多 1 MiB。")
            count += 1
            for track in json.loads(row.decode(), object_pairs_hook=unique)["tracks"]:
                total += 1
                require(count <= 10000 and total <= 20000, "申请上限为 10000 题及 20000 次音轨引用。")
                relative_path(data, track["path"], audio=True)
    binding = dict(root=str(data), version=version, codes=["local"])
    result = load_project(ROOT, project, binding)
    require(result["renderer"] in ("standard", "custom"), "只支持通用或自定义页面。")
    require(
        manifest == read_beneath(data, "manifest.jsonl", 64 << 20) and head == checked_head(project),
        "检查期间项目或清单发生变化，请重新运行。",
    )
    require(
        all("steps" not in item or item["steps"] == result["task"]["steps"] for item in result["items"]),
        "自助模式不支持逐题改写步骤。请保留私密提示，联系维护者使用私有审核与手工绑定，切勿公开。",
    )
    digest = hashlib.sha256(manifest)
    for item in result["items"]:
        for track in item["tracks"]:
            digest.update(track["sha"].encode("ascii"))
    publish(
        inbox,
        dict(
            project=project,
            pr=pr,
            head=head,
            data=folder,
            version=version,
            count=count,
            digest=digest.hexdigest(),
            **({"replace_version": replace_version} if replace_version is not None else {}),
        ),
    )
    print(f"私有申请已登记，PR #{pr}，提交 {head}，共 {count} 题。请确认已推送此提交，更新提交后需重新登记。")


class Parser(argparse.ArgumentParser):
    def error(self, message):
        super().error("参数有误，请用 --help 查看用法。")


def main():
    parser = Parser(description="使用已推送的提交，在私有交付目录登记 PR 绑定申请。不会上传到 GitHub。")
    parser.add_argument("--project", required=True)
    parser.add_argument("--pr", type=int, required=True)
    parser.add_argument("--inbox", type=Path, help="已授权交付目录的绝对路径")
    parser.add_argument("--data", type=Path, help="包含 manifest.jsonl 的子目录的绝对路径")
    parser.add_argument("--version", required=True)
    parser.add_argument(
        "--replace-version", help="换版时填写当前线上版本号，表示已安排旧答卷导出并同意换版。首次上线省略。"
    )
    try:
        args = parser.parse_args()
        if args.inbox is None and args.data is None:
            require(sys.stdin.isatty(), "请在交互终端运行，或在可信环境同时指定 --inbox 和 --data。")
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                args.inbox = Path(getpass.getpass("请粘贴交付目录的绝对路径，输入将隐藏 > "))
                args.data = Path(getpass.getpass("请粘贴数据子目录的绝对路径，输入将隐藏 > "))
        require(args.inbox and args.data, "请同时提供或省略 --inbox 和 --data。")
        submit(**vars(args))
    except RequestError as error:
        parser.exit(1, f"{error}\n")
    except subprocess.SubprocessError:
        parser.exit(1, "请检查 Git 仓库和当前提交。\n")
    except Exception:
        parser.exit(1, "无法登记。请检查目录权限、题单、WAV 和页面定义，并用本地预览复测。\n")


if __name__ == "__main__":
    main()
