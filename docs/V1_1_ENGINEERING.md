# X55 Platform v1.1 工程化完善说明

状态：**Windows 离线工程完善；未连接 X55、未启动 WSL、未修改生产入口/配置/存档、未执行实机审计或临时入口。**  
v1.0 的 71 项测试仍保留全部通过；v1.1 后共 **150 项 unittest 全部通过**（见 [TEST_RESULTS.md](TEST_RESULTS.md)）。

| 复核问题 | v1.1 处理 | 主要位置/证据 |
|---|---|---|
| save_root 尾斜杠、`.`、`..` 等价路径漏检；声明路径≠引擎实际写入 | 路径规范化、大小写冲突、父子重叠、symlink/真实路径、`save_root_actual` 与写档许可分离；schema v1→v2 迁移 | `x55platform/paths.py`, `config.py`; [SAVE_PATH_MODEL.md](SAVE_PATH_MODEL.md); `test_save_paths` 15项 |
| 单实例只在内存 | 真正 OS 文件锁 + JSON sidecar；并发竞争、异常退出、残留/孤儿 payload、安全恢复；日志 | `x55platform/locking.py`, `launch.py`; [SINGLE_INSTANCE_LOCK.md](SINGLE_INSTANCE_LOCK.md); `test_lock` 10项（含 6 进程竞争） |
| 公共策略只有 Python 数学验证 | 共享向量（24 例）同时驱动 Python 参考与 C++17 header-only 实现；本地 g++ 实测一致 | `spec/shared_vectors.{json,tsv}`, `cpp/include/x55/input_policy.hpp`; [POLICY_PARITY.md](POLICY_PARITY.md); `test_cpp_parity` |
| 现有 76 款配置草案 | 生成 76 个独立草案；未知路径/能力显式标记，全部 `save_root=null`、无写档许可 | `drafts/`；`tools/generate_game_drafts.py`; `test_drafts` 7项 |
| 配置迁移、错误诊断、日志、启动前检查 | schema v1/v2 + `migrate-config`；结构化 `diagnose` / `preflight`；JSONL audit；硬门禁 | `config.py`, `diagnostics.py`, `audit.py`, `cli.py`; `test_migration`, `test_diagnostics` |
| 实机审计/临时入口未准备 | 只读审计工具（命令白名单 + dry-run）与临时入口部署方案（不执行） | `tools/rocknix_readonly_audit.py`; [REAL_DEVICE_PLAN.md](REAL_DEVICE_PLAN.md); `test_readonly_audit` |
| 异常场景测试不足 | 设备断开/重复输入/崩溃/重连/异常分辨率/配置损坏/锁竞争与孤儿 | `test_robustness` 20项 + `test_lock` + `test_save_paths` |

## 1. 保存路径模型（修复复核第1点）

v2 配置把“声明”和“实际”分开：

```json
{
  "schema_version": 2,
  "game_id": "aikagi-2",
  "hosts": {
    "aether": {
      "resource_path": "/storage/x55-tf2/x55-tf2-games/aikagi-2",
      "save_root": "saves/aikagi-2/aether",
      "save_root_actual": null,
      "overrides": {}
    }
  }
}
```

- `save_root`：**声明位置**（逻辑/计划保存根），非 null 只代表做了声明。
- `save_root_actual`：**引擎实际写入位置**的观测结果；`null` 表示尚未核实。
- 只有 `save_root_actual` 非 null 且与 `save_root` 规范化/真实路径一致，才 `save_root_verified=true`；`LaunchManager.start(..., save_write=True)` 用 `require_verified_save_root()`，**仅有声明路径也会被拒绝**。`preflight --save-write` 同样报 `E_SAVE_NOT_VERIFIED`。
- 比较前统一：`\`→`/`、重复斜杠、尾斜杠、`.`、`..` 归一；跨宿主/跨游戏检查 **duplicate / case_collision / overlap**（父目录包含子目录）；symlink/真实路径通过 `PathResolver(base_dir, virtual_symlinks)` 的 `realpath` 或虚拟别名映射到同一 canonical identity。测试用 NTFS directory junction 验证真实文件系统别名（Windows 无 symlink 权限也可用 junction）。
- 配置声明 vs 实际不一致（mismatch/overlap）直接 ConfigError；`save_root_actual` 也不能与其他宿主 root 冲突。
- v1 配置仍可读：自动内存迁移为 v2（为每个 game.host 补 `save_root_actual:null`，不改变原始文件）；`python -m x55platform migrate-config --source <old> --output <new>` 落盘新副本，源不动。
- **《樱之刻》等正式存档仍全部未知**：bundled config 的 6 个非空 save_root 都只是逻辑示例，`verified_save_roots=0`；所有草案 `save_root=null`。未观测不宣称。

详细规范与测试见 [SAVE_PATH_MODEL.md](SAVE_PATH_MODEL.md)。

## 2. 跨进程单实例锁（修复复核第2点）

`x55platform/locking.py` 实现 OS advisory file lock（Windows `msvcrt.locking`，POSIX `fcntl.flock`）+ 独立 JSON sidecar（避免 Windows 锁住字节导致无法读 owner）。`LaunchManager.start()` 在改变任何内存状态前获取；`finish()`/`close()` 释放并清 sidecar；`preflight` 只 inspect，不抢锁。

覆盖：

- **并发竞争**：6 个独立子进程同一 barrier 竞争，恰好一个成功，其余 `AlreadyRunningError` 且回报 holder PID/token/game；失败者不会杀或替换 holder。
- **重复启动**：同一/不同 manager、同一/不同 game 均拒绝。
- **异常退出/进程崩溃**：子进程持锁后 `os._exit(9)`，OS 自动释放锁；下一次 start 读取 stale metadata、确认 payload PID 已死，安全覆盖并记录 `stale_cleared`；日志可查。
- **进程残留/孤儿 payload**：owner 死后 sidecar 记录的 payload 仍存活时，`start` 抛 `OrphanSessionError`，不会自动启动第二个游戏；`recover_stale_session()` 在 orphan 存活时拒绝清理（`payload_still_alive`），只在该 PID 退出后清理；`force=True` 不是自动路径。
- **安全恢复**：`recover_stale_session()` 永不抢占活锁；`inspect_lock()` 报告 active/metadata/holder_alive/payload_alive/stale；日志记录 start/exit_request/finish/start_rejected/recover_stale。
- **已知边界**：锁只保护经过平台 `LaunchManager` 的启动路径；在平台之外直接用旧脚本启动的游戏不会持锁，平台无法凭文件锁看见它；`runemu`/`existing_service` 如果绕过平台启动，需要后续实机入口统一或只读审计确认。本轮没有修改系统启动路径。

细节见 [SINGLE_INSTANCE_LOCK.md](SINGLE_INSTANCE_LOCK.md)。

## 3. 公共策略 C++/Python 同源验证（复核第3点）

- **共享向量**：`spec/shared_vectors.json`（24 cases）和 `spec/shared_vectors.tsv` 由 `tools/generate_shared_vectors.py` 从 Python 参考生成；覆盖 20/30/60/120Hz、4:3/16:9/超宽、死区/曲线/斜向、光标 3499/3500ms、短点击 20Hz、native、START 独立、SELECT+START、L1 三键、START→SELECT、焦点/断开 neutral、D-pad、窗口 resize。
- **C++17 header-only**：`cpp/include/x55/input_policy.hpp` 移植了同一 `InputCore` 状态机（指针数学、viewport、clicks、START guard、chord、focus/disconnect/suspend、neutral、cursor hide）；`cpp/tests/shared_vector_runner.cpp` 读取同一 TSV。
- **实测一致性**：本地 MinGW g++ 16.1.0 编译 `-std=c++17 -O2`；`python tools/run_cpp_parity.py` → **24 cases, 0 mismatches**；`tests/test_cpp_parity.py` 同时校验 Python 参考与 C++ 输出。无 C++ 编译器时仅 C++ 用例 skip，Python 向量仍测试。
- **共用配置**：C++ 不解析 JSON（避免把 JSON 库/游戏配置耦合进引擎）；host 从 `ResolvedConfig` 取字段填 `Config`/`Viewport`，或由构建期生成常量头。真实引擎 Aether/artemis-compat C++ 接入以该头为唯一策略实现；Python helper 继续用 `InputCore` 同一向量验收。
- **防分叉流程**：任何策略改动先改 Python reference + 向量生成器 → 重新生成 `spec` → 跑 `python tools/run_cpp_parity.py` 与 `python run_tests.py` → 两者都过才可进入实机；禁止只改 C++ 或只改 Python 后不同步向量。

详见 [POLICY_PARITY.md](POLICY_PARITY.md)。

## 4. 76 款游戏配置草案（复核第4点）

- `drafts/games/<game_id>.json` **76 条**，由 `tools/generate_game_drafts.py` 从本地快照生成；`drafts/SUMMARY.md` 人工摘要；`drafts/MANIFEST.json` 机器清单。
- 路由计数与 `frontend-audit-2026-12-19.md` 一致：Aether 35、artemis-compat 2（aikagi-2/3）、YU-RIS 16、Ren'Py 12、AliceHub 4、Majiro 1、Siglus 1、mkxp-z 2、RPG Maker MZ 1、PortMaster 2；不含 scanner，移除 yuris-holy-maid，新增 yuris-byoutou-r。
- 来源：旧 entries 快照、gamelist、当前 YU-RIS prod launcher key→ROOT、Ren'Py run.sh、Majiro runner、PortMaster/runemu 旧 entry、HANDOFF 当前 YU 名单。
- **未知项显式**：`save_root`/`save_root_actual` 全部 null；所有 `unknowns` 非空；`resource_path` 67 个候选（均带 `pending_x55_reverify`），9 个 null（artemis 2、AliceHub 4、Siglus 1、mkxp-z 2），原因写入草案；除 aether/artemis-compat 外 39 款 host 能力 `host_not_yet_modeled_unknown`（没有为未实现引擎猜测 lifecycle/input_mode/exit_method）。
- 草案不写入 `config/`、不被 ConfigStore 加载；`resource_path` 候选不是实机核实结论，`save_root_candidate`（仅 Ren'Py 12 条来自 run.sh 的 savedir 参数）也只是候选，未写档许可。

详见 [drafts/SUMMARY.md](../drafts/SUMMARY.md) 与草案内 `evidence/unknowns`。

## 5. 版本迁移、错误诊断、日志、启动前检查（复核第5点）

- **schema_version=2** 当前；支持读取 v1 并自动迁移到内存（`store.migrations` 记录）；`migrate-config` 写到新目录并校验；未知版本（3/True 等）拒绝；幂等；不改源目录；不覆盖非空目录除非显式 `--overwrite`（只替换自有 JSON 布局）。
- **错误诊断**：`python -m x55platform diagnose`（或 `diagnose_config()`）返回 `{ok, summary, save_paths, migrations, issues}`；非法 JSON/版本/路径/适配器给出结构化 code（`E_CONFIG_JSON`, `E_SCHEMA_VERSION`, `E_SAVE_PATH`, ...）；`diagnose` 非零退出码便于脚本 gate。
- **启动前检查**：`python -m x55platform preflight <game> [host] [--save-write]`（或 `preflight()`）不启动/不抢锁/不写日志，检查 save actual、lifecycle 能力、lock 状态、stale/orphan、管理失败；返回 `E_SAVE_NOT_VERIFIED`, `E_ALREADY_RUNNING`, `E_ORPHAN_PAYLOAD_ALIVE`, `E_MANAGEMENT_UNAVAILABLE`, `W_STALE_LOCK_METADATA`, `W_LIFECYCLE_CAPABILITY` 等 issue。
- **日志**：每次 launch manager 写 JSONL 到 `lock_dir/events.jsonl`（默认 `.state/events.jsonl`，可用 `X55_PLATFORM_STATE_DIR`/`log_path` 覆盖）；事件含 UTC ts、pid、game/host、owner、lock token、payload pid、stale_cleared、graceful/exit_code、governor/focus；追加，不覆盖旧历史。测试覆盖 start/exit_request/finish/rejected/stale/recover。

## 6. 只读审计工具 & 临时入口方案（复核第6点）

- `tools/rocknix_readonly_audit.py`：面向 X55 的只读采集器（未来运行，本轮**未执行**）。采集 `/proc` 进程+cmdline+cgroup、systemd games.slice/scope、Sway outputs/inputs/tree/seats、输入设备、CPU governor、`/tmp/.process-kill*`、ES/entries 哈希、pactl 音量等；命令只允许 allowlist（uname/df/systemctl 只读动词/swaymsg get_*/pactl get*），无 shell；`--dry-run` 可离线审查计划；`--output` 仅写用户指定报告路径。
- [REAL_DEVICE_PLAN.md](REAL_DEVICE_PLAN.md) 给出实机空闲后的步骤、停止点、临时入口方案与回滚；模板见 [templates/x55exp-entry.sh](templates/x55exp-entry.sh)（明确“未安装”）。
- 本轮不连接 X55/WSL、不执行审计、不安装任何临时入口。

## 7. 异常场景与测试增量（复核第7点）

新增模块测试：`test_save_paths` 15、`test_migration` 5、`test_lock` 10、`test_diagnostics` 10、`test_robustness` 20、`test_drafts` 7、`test_readonly_audit` 5、`test_cpp_parity` 3；原有模块新增：`test_launch` +1、`test_cli` +3；总计从 71 → **150**。

覆盖异常：设备断开/恢复 neutral、重复 down/up、短按洪泛、退出 chord 重武装、断开中断 chord、挂起中断 chord、游戏崩溃退出码/重启、锁竞争/崩溃/孤儿、异常宽高比/tiny stage、错类型/截断/重复键 JSON 缺失目录、声明/实际路径冲突、symlink junction。

## 8. 本轮未做 / 仍需实机

- 没有连接 X55、没有启动 WSL、没有执行 `rocknix_readonly_audit.py` 的实机采集，没有临时入口，没有真实 x55-run/cgroup/kill/休眠/输入设备验证。
- `save_root_actual` 尚无任何实机观测；76 份草案的 resource 路径均未在本次重新读取设备核对。
- 锁只覆盖平台管理的启动；旧 launch 路径绕过平台时不可见（后续入口统一或实机审计确认）。
- 运行 v1.1 的新测试会调用本地 `g++` 编译 C++ parity harness（仅本地离线编译）；无 C++ 编译器时 C++ 用例 skip，Python 用例仍可运行。
