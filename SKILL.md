---
name: l4d2-map-deployer
description: 通过 Steam 创意工坊 ID 或名称查找 L4D2 地图和依赖，在本地并发下载、按版本与 SHA-256 校验，按需压缩上传到 Linux 专服并验证重启。Windows、Linux 和 WSL 共用一套 Python 流程。
allowed-tools:
  - Bash
  - Read
  - Write
  - AskUserQuestion
---

# L4D2 创意工坊地图自动部署

所有操作在当前读取的 SKILL.md 所在目录执行，沿用该目录的配置。使用本机可用的 Python 3.9+ 解释器，以下以 python 表示，可替换为 python3、py -3 或解释器绝对路径。通过工具的工作目录参数切换目录，将地图名和路径作为独立参数传给 Python。原生 Windows 同样直接运行 Python。

本机只需 Python 标准库。双端模式使用 OpenSSH 密钥认证，远端需 Linux、Python 3.9+ 和 tmux。两端 rsync 都支持 Zstd 时自动使用三级压缩，否则走 SSH 压缩和断点续传。由脚本负责路径转换、传输、校验和安装。

## Step 0：检查配置

读取当前技能目录中的 `l4d2_config.json`。如果配置已存在，直接沿用。如果缺失，以 `l4d2_config.example.json` 为模板，只询问用户尚未提供的配置。

- 确认默认范围为双端（`both`）或仅本地（`local_only`），以及本机已有的 `left4dead2/addons` 绝对路径。可提供模板中的 Steam 路径供选择。
- 双端时收集 SSH 主机、端口（默认 22）、用户名（默认 root）、当前环境的 SSH 私钥路径（默认 `~/.ssh/id_ed25519`），以及服务器 addons 绝对路径（默认 `auto` 自动查找）。使用密钥认证。
- 将范围写入 `deploy_mode`、本机目录写入 `local.local_addons_dir`。仅本地时可省略 server。用 Python 的 json.dump 按 UTF-8 写入配置，正确保留盘符和反斜杠。配置完成后继续处理地图。

## Step 1：确认地图和依赖

1. 如果用户给出了明确的工坊链接、数字 ID 或形如 `名称_3851243217.vpk` 的名称，直接采用 ID。把文件名中的末尾 ID 和扩展名去掉作为前缀。只有数字 ID 时可省略前缀，默认使用主图标题。
2. 只有地图名称时，运行 `python fetch_list.py "地图名"`，先展示返回的最多五项标题、描述、ID、订阅量、大小和更新日期，再请用户按序号或 ID 选择。序号越界时请用户重新选择。
3. 执行 `python check_deps.py 3851243217`，用实际目标 ID 替换示例。展示检测到的必需物品，将主图放在首位，依赖依次追加，组成一个逗号分隔的 ID 参数。没有依赖时只传主图 ID。检查失败时先解决网络问题。

## Step 2：部署

读取 `l4d2_config.json` 的 `deploy_mode`。已有 `both` 或 `local_only` 直接沿用。设为 `ask` 或缺失时询问用户本次范围，追加 `--mode both` 或 `--mode local_only`。用户明确指定本次范围时直接追加对应的覆盖参数。

从当前技能目录启动一次任务。以下示例中的 ID 列表和前缀替换为本次选择。

```text
python download.py "3851243217" "Dead Center Christmas Edition Director s Cut" --deploy --restart --background
```

- 本地默认 12 路连接，每段 8 MiB。多个文件共享前缀，文件名为 `前缀_工坊ID.vpk`。每个完整文件排队上传，同时下载下一项。服务端只接收和校验文件。
- 只处理本次工坊元数据对应的文件。相同版本先核对本地 SHA-256，远端相同文件跳过上传。非 VPK 项目在状态中标记为 skipped。
- 首次使用新版时，旧文件可能需要重新下载一次以建立版本记录。两端暂存文件均通过校验后才安装。双端模式下 `--restart` 只在远端有变更或上次重启待恢复时重启一次。仅本地模式自动跳过服务器操作。
- 服务使用 tmux 的 l4d2 会话，脚本查找当前目录或上级目录的 start.sh，并通过新 srcds_linux PID 验证重启。用户指定不重启时省略 `--restart`。

## Step 3：跟踪和验证

记录启动命令返回的 PID 和状态文件位置。后台启动成功只表示进程已经启动。每隔 10 到 30 秒读取 `l4d2_temp_dl/status.json` 和 `l4d2_temp_dl/download.log` 的末尾，直到本次任务结束。核对 PID、ids 和 state。

- `running` 时继续等待。网络断连或长时间无进度时，先确认本地 PID 是否在运行。已有任务占用目录时读取该任务的状态。
- `failed` 时检查 error、failed 和日志，保留断点。确认原任务已退出并排除故障后，重跑同一条命令。持续低速可追加 `--min-speed 0` 或下调 `--workers`，续传保持原来的 `--chunk-size`。SSH 失败检查密钥、端口和目标目录。服务重启失败检查 tmux 窗格、启动脚本和控制台日志。
- `completed` 时核对 files 非空及 output_dir 中对应文件。local_changed 和 remote_changed 是各端本次实际更新的文件。restarted_pid 有值才报告已重启。需要核实地图识别时，在已确认的 L4D2 控制台运行 maps 加地图名前缀并检查输出。
- 脚本自动移除已安装的下载副本。保留版本摘要、状态日志和其他任务的断点。避免通配符复制、整目录清理或重复发送重启命令。

向用户报告主图和依赖 ID、两端部署位置、跳过项及实际重启状态。只下载时省略 `--deploy --restart`，输出为 `l4d2_temp_dl/vpk` 中本次 files 指定的文件。
