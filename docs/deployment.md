# 从主分支发布与回退

仅供有服务器授权的维护者和运维 Agent。代码、运行数据和可信控制程序各自独立。公共仓库看不到真实的登录配置和路径。

## 第一次安装

以下以 Linux 用户级 systemd 和已有正式数据库为例。新实例先准备独立的运行目录、凭据和数据库，禁止把本地演示端口直接开放到公网。

```bash
umask 077
S="$HOME/.local/share/listening-workbench"
mkdir -p "$S" "$S/ops" "$S/audit" "$S/releases" "$S/bindings" "$S/backups"
python3 -m venv "$S/venv"
"$S/venv/bin/python" -m pip install -r requirements.txt
cp ops/*.py "$S/ops/"
cp audit/*.py audit/*.md audit/*.json "$S/audit/"
mkdir -p "$HOME/.config/systemd/user"
cp ops/workbench*.service ops/workbench*.timer "$HOME/.config/systemd/user/"
systemctl --user daemon-reload
```

控制程序只从已复核的版本复制。不要让定时器用候选版本覆盖它自身。使用已有服务的站点应保留原有监听地址、代理和服务名，单独核对启动命令。部署程序需要 Git、已授权的 GitHub CLI 和读取仓库及检查状态的权限。无需公网入站部署端口。

### 运行目录

正式环境私下准备 `credentials.json`，格式为对象，含随机生成的 `session_secret`、整数 `version`、数组 `codes`。每条凭据有独立 `id`、`role`、随机 `passcode` 和可用的旧项目 `regions` 数组。用 `secrets.token_urlsafe(32)` 独立生成密钥及访问码。无旧任务时 `regions` 设为空数组，`datasets.json` 写入 `{"datasets":[]}`。保护目录权限 0700、文件 0600。更改登录策略后递增凭据版本。

通过私有 `projects.json` 绑定数据集、版本与允许的凭据 ID，详见 [项目接口](project-api.md)。真实清单和文件均不放进版本库。先准备好新版本的私有映射，再合并对应项目 PR。若只改映射，也要配套发布新的主分支提交。激活时会按提交版本保存映射快照。紧急撤权应立即禁用对应凭据并更新其版本，不要等待发布。

### 节点部署配置

在 `$S/deploy.json` 中写入以下字段，所有路径换成机器上的绝对路径，预发布端口和正式端口必须不同。音频根目录按操作系统路径分隔符分隔，使用尽量小的范围。

```json
{
  "state": "/srv/listening",
  "runtime": "/srv/listening-data",
  "backup_dir": "/srv/listening/backups",
  "repo": "realogisosetsuna/listening-workbench",
  "python": "/srv/listening/venv/bin/python",
  "unit": "workbench.service",
  "listen": ["127.0.0.1:8080"],
  "port": 8080,
  "stage_port": 18090,
  "regions": [],
  "settings": {
    "WORKBENCH_FFMPEG": "/usr/bin/ffmpeg",
    "WORKBENCH_AUDIO_ROOTS": "/srv/speech",
    "WORKBENCH_FLAC_CACHE": "/srv/listening-data/flac",
    "WORKBENCH_YIELD_REPORT": "/srv/listening-data/reports"
  }
}
```

`state` 必须与安装目录 `$S` 一致。示例用 `/srv/listening` 作为占位。仅配置实际需要的附加路径。已有旧任务可将 `regions` 设为需要验证的地区键。操作前确认备份目录容量足以容纳演练副本和独立备份。

已有站点在启用定时器前，先把已验证的可回退代码放到 `$S/releases/legacy`，由 `$S/current` 软链接指向它。旧代码需兼容 `create_app(runtime_dir=...)`，如有必要在独立测试机验证原环境。旧版启动适配提供健康检查和空项目列表。全新站点可用已核准的本仓库首版作为该基线，初次创建数据库时单独运行一次 `WORKBENCH_RUNTIME=/private/runtime python -c 'from server import create_app; create_app()'`，替换示例路径。保留既有实例时不要重新引导正式库。

## 发布

```bash
"$S/venv/bin/python" "$S/ops/deploy.py" --config "$S/deploy.json" --stage-only "$PWD"
"$S/venv/bin/python" "$S/ops/deploy.py" --config "$S/deploy.json" --approve-core "$(git rev-parse HEAD)"
systemctl --user enable --now workbench-deploy.timer
```

第一步只在私有临时目录用 SQLite 在线备份、全新临时密钥及测试端口检查已复核的代码。核对三类角色、可见项目、旧任务音频、绑定及记录数量。不要对陌生代码运行此步骤。第二步仅在指定提交就是最新主分支且同一提交已通过 push CI 时允许部署。首次安装应确保服务具有开机启动配置，必要时单独启用用户服务。

定时器约每两分钟检查一次。仅自动发布受保护主分支中的普通项目文件和文档新增或修改。公共代码、依赖、工作流、删除、迁移等需要独立代码复核和按 SHA 提升。依赖及控制程序需单独更新。主分支上积累了核心改动时，后续项目也会等待这次提升。新任务在服务器完成授权绑定、独立演练和发布后才可访问。

## 回退与检查

```bash
systemctl --user status workbench-deploy.timer
journalctl --user -u workbench-deploy.service -n 40
curl -fsS http://127.0.0.1:8080/healthz
"$S/venv/bin/python" "$S/ops/deploy.py" --config "$S/deploy.json" --rollback
```

切换前通过 SQLite 在线备份保存答卷。检查健康端点失败会自动切回原代码并暂停自动发布。手动回退会先对上一版本及其绑定快照演练，也会暂停。维护者确认故障已排除后才可清除 `$S/paused` 标记。代码回退不覆盖正在收集的回答。仅允许向后兼容的数据变更自动上线。破坏性迁移需单独设计恢复和写入冻结方案。备份含私有答卷，定期检查容量与保留策略，切勿上传到 GitHub。

审查定时器的独立配置和权限见 [自动审查](automation.md)。
