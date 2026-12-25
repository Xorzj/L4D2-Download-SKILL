# L4D2 创意工坊地图部署

用同一套 Python 脚本在 Windows、Linux 或 WSL 下载地图，安装到本机，并按需同步到 Linux 专服。地图数据从本机上传到服务器，适合出网流量有限的专服。

## 安装和配置

将仓库克隆到当前工具的技能目录，目录名为 `l4d2-map-deployer`。例如在 Codex 的 skills 目录执行以下命令。

```text
git clone https://github.com/Xorzj/L4D2-Download-SKILL.git l4d2-map-deployer
```

在技能目录使用 Python 3.9 或更高版本。下文的 `python` 代表本机 Python 3 解释器，可以使用 `python3`、`py -3` 或解释器绝对路径。脚本只依赖 Python 标准库。

首次使用时由技能收集配置，也可复制 `l4d2_config.example.json` 为 `l4d2_config.json` 并填写。配置文件保留在本机。

| 配置项 | 用途 |
| --- | --- |
| `deploy_mode` | `local_only` 仅本地，`both` 双端，`ask` 由技能每次询问 |
| `local.local_addons_dir` | 已有的本机 addons 绝对路径。原生 Windows 直接使用盘符路径，WSL 自动映射到 /mnt 下的挂载点 |
| `server.host`、`server.port`、`server.username` | SSH 主机、端口和用户名，默认端口 22，默认用户 root |
| `server.ssh_key_path` | 本机 OpenSSH 密钥路径，默认 `~/.ssh/id_ed25519` |
| `server.remote_addons_dir` | 专服 addons 绝对路径，填 `auto` 搜索首个 left4dead2/addons |

仅本地时可省略 server。双端需要本机 OpenSSH 客户端以及已配置好密钥登录的 Linux 服务器，远端需 Python 3.9+。自动重启使用服务器上的 tmux 会话 `l4d2` 及其当前目录或上级目录的可执行 `start.sh`。

## 使用

直接向技能提供地图名称、工坊链接或 ID。技能会检查依赖并自动传入主图和依赖列表。手动运行时可先查找地图和依赖，再把所有 ID 放进第一个参数，以英文逗号分隔。

```text
python fetch_list.py "Dead Center Christmas"
python check_deps.py 3851243217
python download.py 3851243217 "Dead Center Christmas Edition Director s Cut" --deploy --restart
```

| 参数 | 行为 |
| --- | --- |
| `--deploy` | 按配置下载、校验和安装。省略时仅下载到 `l4d2_temp_dl/vpk` |
| `--restart` | 双端安装有更新后重启一次并核验新进程，重试时可恢复待完成的重启 |
| `--mode local_only` 或 `--mode both` | 覆盖本次部署范围 |
| `--config` | 选择其他配置文件 |
| `--background` | 返回后台 PID，进度写入 `l4d2_temp_dl/download.log` |
| `--workers`、`--chunk-size` | 单文件默认 12 路连接，每段 8 MiB，续传时保持分段大小一致 |

## 传输与恢复

- 先从 Steam 获取文件版本和大小。本机直接分段下载，校验 Range 和文件长度。单连接连续 20 秒低于 512 KiB/s 时重连，每段最多尝试 8 次。`--min-speed 0` 可关闭低速检测。CDN 忽略 Range 时回退到单连接完整下载。
- 部署模式保留版本和 SHA-256 摘要。再次安装同一版本时校验已安装文件，匹配就复用。旧版本安装没有摘要，首次运行可能重新下载。按 `查询名_工坊ID.vpk` 命名，非 VPK 依赖会跳过。
- 本地下载下一项时，上一项通过一个上传任务同步。两端 rsync 均支持 Zstd 时使用三级压缩和断点目录，否则自动使用 SSH 压缩，核对已有前缀后续传。远端按 SHA-256 跳过相同文件。
- 只安装本次清单中的文件。两端在各自 addons 的 `.l4d2-staging` 下暂存，校验完整批次后发布。部署完成后移除已安装的下载副本，保留摘要和日志。
- 后台运行时检查 `l4d2_temp_dl/status.json` 的 pid 和 ids，等待 state 为 completed。files 列出文件，local_changed、remote_changed 列出更新，restarted_pid 记录已验证的新进程。失败时保留临时文件，排除故障后重复原命令。运行中的任务由目录锁保护。

## 许可

MIT
