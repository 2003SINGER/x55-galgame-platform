# 实机只读审计与临时入口部署方案（v1.1 准备，未执行）

> **本轮没有连接 X55、没有启动 WSL、没有执行下面任何命令，也没有修改生产 entry/config。**  
> 等第二条/第三条线释放 X55 与 WSL，并且用户明确允许后，才可按本方案推进 v1.2 实机阶段。

## 1. 目标与约束

目标：用最小改动验证 v1.1 平台在真实 ROCKNIX 上的生命周期/输入/退出/休眠/存档，而不破坏当前 76 款游戏入口。

约束：

- 先只读审计，后临时入口；不覆盖、不删除任何现有 `entries/*.sh`、profile、launcher、正式存档。
- 不运行两个游戏；不新增常驻守护进程；不在平台之外另起 kill 管理器；不重构游戏菜单/存档/历史。
- 所有生产入口在临时实验期间保留可一键回退的原文件；回退见 [ROLLBACK.md](ROLLBACK.md)。
- 所有“实际路径/能力”必须由审计/实机观测填写；草案与候选路径不当作事实。

## 2. 阶段 A：只读审计（先做，不改任何东西）

### 2.1 工具

`tools/rocknix_readonly_audit.py`：

- 读取 `/proc/<pid>/{comm,cmdline,cgroup}`、`/proc/bus/input/devices`、`/sys/devices/system/cpu/cpu*/cpufreq/scaling_governor`、`/tmp/.process-kill*`、`/storage` 下的选定文件/entries 哈希；可选读 `es_systems.cfg`。
- 调用**只读**命令：`uname -a`, `df -m /storage`, `systemctl is-active/show/status/list-units`（只读），`swaymsg -t get_*`, `pactl info/get-default-sink/get-sink-volume`。
- 无 shell；`subprocess` 只允许 allowlist；不存在 start/stop/restart/exec/kill/systemd-run 等；`--dry-run` 只输出计划，不采集/不写。
- 报告输出到 stdout（默认）；`--output` 只写操作者指定的报告文件，不改被审计系统状态。
- 审计前可在 Windows 本地审查 `python tools/rocknix_readonly_audit.py --dry-run`（已做，测试 `test_readonly_audit.py`）。

### 2.2 建议采集命令（未来实机；现在不执行）

把脚本复制到 X55 的临时目录（例如 `/storage/x55-port-tests/platform-test/tools/`），在无游戏运行时执行并捕获到 Windows 本地：

```sh
# 仅在 X55 上、用户批准后；输出重定向到 PC/本地报告文件，不在设备上改配置
python3 /storage/x55-port-tests/platform-test/tools/rocknix_readonly_audit.py \
  > /storage/x55-port-tests/platform-test/audit-$(date +%Y%m%d-%H%M%S).json
```

若设备 Python 版本/路径不同，先只读确认 `python3 --version`。报告 JSON 采用 `audit_schema_version=1`；不要直接公开包含无关进程敏感信息的完整报告。

采集前后各跑一次（采集本身只读，但系统运行状态可能变化）：

1. **空闲 ES 状态**：无游戏、无 helper、ES 焦点；记录 baseline。
2. 对至少一个 Aether 游戏、一个 artemis-compat 游戏、一个 Ren'Py 游戏、一个 YU-RIS 游戏，按当前旧入口启动并等待 title/正文；**只读**采集运行态（不改输入/不写档）后正常退出，再采集回空闲状态。此步骤本身可能需要临时入口或旧入口操作，属于后续实机许可；先只做空闲 baseline。
3. 休眠状态：用现有电源键/系统行为进入一次 fake-suspend，采集冻结后状态，再恢复；不要修改系统配置。
4. 如需验证系统热键，先只读观察 `input_sense` 配置/日志与 `/tmp/.process-kill-data`；真正按 L1+... 会结束游戏，先在临时会话/可丢弃测试游戏上做，不在正式进度上做。

### 2.3 审计必须回答的问题（对应 76 草案）

| 问题 | 记录字段/证据 | 用途 |
|---|---|---|
| 实际 ES 入口命令/路径 | `es_systems.cfg` 文本或哈希、`entries/*.sh` 哈希 | 确认旧路径未变；draft route |
| 每个 launcher/game/helper 的 PID、cgroup | `processes[].pid/cmdline/cgroup` | 是否在 `games.slice`，助手是否随游戏退出 |
| games.slice / scope 状态 | `systemctl show/list-units` + `/proc` cgroup | 生命周期模型（runemu/existing/x55_run） |
| `/tmp/.process-kill-data` | 文件内容（仅在空闲/运行态对比） | 系统热键能否识别，登记格式 |
| Sway 窗口/焦点/输入 | `swaymsg get_tree/outputs/inputs/seats` | 焦点切换、app_id、输入设备、letterbox 输出 |
| CPU governor | `cpu_governors` | 退出后恢复基线；休眠前后 |
| 实际 resource 路径 | entry 脚本 + launcher 参数 + 进程 cmdline + cwd | 回填 76 草案（尤其 artemis/AliceHub/Siglus/mkxp 未知） |
| 实际 save 写路径 | 无写档先只读目录/启动日志；写档实验需备份/隔离并原生 SAVE | `save_root_actual` 来源，不能猜 |
| 真实输入设备/速度 | `input_devices` + 后续实机对照（v1.3） | 校准系统加速/SDL/Wayland；离线数学不等于实机 |

### 2.4 审计后更新

- 把审计报告摘要/哈希写入 `docs/REAL_DEVICE_AUDIT.md`（新文件），并更新 `drafts/` 草案字段（生成器或手审记录）；未知仍未核实就保持 null。
- 运行 `python -m x55platform validate` / `diagnose` 检查新 config；`preflight` 检查。
- 只有审计确认的 host 能力才写 `config/hosts`；只有实测确认的 resource 才填 `resource_path`；只有原生 SAVE 观测 + 一致性验证才填 `save_root_actual`。

## 3. 阶段 B：临时入口部署（审计通过后，单款试）

### 3.1 先决条件

- X55/WSL 均空闲；没有游戏/helper/测试服务在跑；baseline 干净。
- v1.1 config 的 `preflight` 对目标 `(game, host)` 为 ok（仅 warning 可接受）；目标 host 是已有运行时 config 的 `aether` 或 `artemis-compat`（先不碰 existing_service/runemu）。
- 选择一个**裸启动**游戏（建议 Aether《樱之刻》或 Aether《爱之钥》之一；避免先动有正式存档/进度风险的作品）。若《樱之刻》有既有存档/测试挂载，先只用只读/副本验证，确认没有残留再选。
- 目标游戏的正式 `entries/<game>.sh` 与 `gamelist.xml` **不修改**。

### 3.2 临时入口方式（避免覆盖生产入口）

**首选：SSH/终端临时会话（不改 ES 菜单/entry）**：

- 把临时平台文件放到独立目录 `/storage/x55-port-tests/platform-test/`（工具、config、state、日志），不改 `/storage/x55-port-tests/entries`。
- 先运行只读检查；再在现有 Sway/Wayland 环境下手工执行未来 `x55-run`（v1.2 待实现）启动目标游戏：
  ```sh
  # 未来占位命令，当前 x55-run 不存在；不要现在执行。
  /storage/x55-port-tests/platform-test/bin/x55-run \
    --state-dir /storage/x55-port-tests/platform-test/state \
    --game <game_id> --host <host_id> --temporary-entry
  ```
- 会话结束后用游戏正常退出路径（SELECT+START 0.6s 或宿主 native quit）；记录输入层 down/up 计数、实际位移、退出码、governor、焦点、残留进程、休眠行为。

**如必须从 ES 列表触发临时入口**（第二阶段，需确认 ES 配置结构后）：

- **不要原地改** `entries/<game>.sh` 或 gamelist 中现有游戏。
- 新建独立临时 entry 文件（例如 `entries/_x55exp-<game>.sh`）和独立临时备注/菜单项；先备份 `gamelist.xml`/相关 `es_systems.cfg` 到带时间戳文件并记录哈希。只添加临时项，不删不改旧项；实验结束按 ROLLBACK 还原备份并 sha256 核对。
- entry 模板见 [templates/x55exp-entry.sh](templates/x55exp-entry.sh)（注释说明未安装/占位；复制后再由实机填写路径，不直接执行模板）。
- 任何时候原始旧 entry 仍在，则回滚只需取消临时项/恢复备份。若不能做到只新增不改动，暂停该步，先只做终端临时会话。

### 3.3 单款验收门（对应 platform-plan 实验 3）

1. **启动**：仅一个游戏/一个 helper manager；cgroup 在 `games.slice`（x55_run）或已识别外部管理；日志 PID/scope 与实测一致。
2. **重复启动**：第二次 start（同/不同进程）被拒绝（AlreadyRunning/锁）；旧游戏不被杀；输出提示 holder。若从 ES 重复点同一游戏，旧 entry/临时 entry 的入口也要调用同一锁（不能绕过）。
3. **正常退出**：SELECT+START≥0.6s 恰好发一次；游戏优雅关闭；无 helper/临时 scope 残留；回到 ES 且焦点正确；CPU/GPU governor 回基线。不能仅凭“画面消失”判断——查进程/cgroup。
4. **紧急/系统退出**：L1+SELECT+START 由 ROCKNIX 处理（三键重叠应用不发 normal exit）；验证系统是否识别该进程（kill-data/scope 登记），不识别则保留适配器 fallback，不硬切换。不要用 `killall`/`pkill -f` 清理。
5. **失焦/焦点恢复**：切换窗口/ES 前景时所有已发 down 被 up；失焦期间无输入注入；回焦需 neutral 后才接受。实机 Sway FocusWatch/SDL focus 接入必须观测。
6. **休眠/恢复**：games.slice 被 fake-suspend 冻结；恢复后不推进剧情/不卡键；输入/音频/音量恢复；无残留。
7. **输入/光标**：与离线 replay 相同事件序列记录实际位移/点击；一次短按事件层应见一次 down/up（若层上正确而游戏没响应，记录为 UI 需二次确认，不误判丢点击）；Aether host cursor 3s 隐藏；artemis 不双光标。
8. **存档隔离**：首选只读/临时副本；`save_root_actual=null` 的 host 不做写档。写入测试只用经备份/隔离的存档，观测到真实路径后回填并校验一致；不覆盖正式存档。

### 3.4 记录与停止条件

- 实时记录到独立日志/截图/哈希；任何一项异常（残留进程、锁失效、焦点/音量/governor 未恢复、存档路径不一致）立即停止后续游戏，执行回滚并记录。
- 只有单款通过全部验收门，才考虑扩到 Aether/artemis 第二款、再进入 v1.3 真实输入统一；不外推一次通过=所有游戏通过。
- 在 `HANDOFF.md` 与 `REAL_DEVICE_RESULTS.md` 记录命令、原始数据、回退哈希、未解决项；未验证继续保持未验证。

## 4. 临时入口回滚清单

1. 终止本次测试会话（正常退出 chord；若崩溃按回滚文档只清理自己的 scope/session；不 `killall`）。
2. 恢复备份的 `gamelist.xml`/`es_systems.cfg`（如改过），移除临时 `_x55exp-*.sh`；核对旧 `entries/*.sh` 哈希未变。
3. 删除/停用 `/storage/x55-port-tests/platform-test/state` 的锁/元数据（仅当确认无进程持有；或让下次启动安全覆盖，不手删活锁）。
4. 校验 ES 在屏、焦点、governor、音量、正式存档哈希；无残留进程/scope。
5. 记录回滚原因与时间到 HANDOFF/ROLLBACK 记录。

## 5. 本轮不执行

- 不复制工具到 X55、不运行 `rocknix_readonly_audit.py` 实机采集、不创建 `/storage/.../platform-test`、不安装模板、不调用任何 `systemctl`/`swaymsg`/`runemu`/游戏、不写正式档。
- `x55-run` 真实实现、X55 上 Python 版本/路径、Sway 命令兼容性等均待实机；本方案是准备文档与安全工具，不是已完成实机验收。
