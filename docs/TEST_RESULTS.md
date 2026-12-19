# 测试结果（Windows 离线，v1.1）

命令（在仓库根目录）：

```powershell
python run_tests.py
python tools\run_cpp_parity.py
```

本轮实测：**150 tests, 0 failures, 0 errors, 0 skipped**（Python 3.14.3 / Windows；约 8 秒，含 g++ 编译 parity harness）。  
原始输出：[tests/results/test-output.txt](../tests/results/test-output.txt)；C++ parity：[cpp-parity.json](../tests/results/cpp-parity.json)（`ok=true, cases=24, mismatches=[]`）；回放矩阵：[replay-matrix.json](../tests/results/replay-matrix.json)；配置摘要：[validate-summary.json](../tests/results/validate-summary.json)；只读审计计划：[readonly-audit-plan.json](../tests/results/readonly-audit-plan.json)。

所有测试只在内存/临时目录与项目只读配置上运行；除测试用的本地 g++ 编译/子进程和 Windows junction 本地临时测试外，不调用真实启动命令、不连接 X55/WSL、不写生产路径。

## 用例分布

| 测试模块 | 用例数 | 覆盖 |
|---|---:|---|
| `test_config`（v1.0） | 26 | 三级继承、深合并/数组替换、schema/枚举/范围、重复 ID、缺宿主、adapter、禁止 executable/command、重复 action/source、cursor/native、service_unit、runemu/exit 双重发送方 |
| `test_input_policy`（v1.0） | 19 | 死区/曲线/600px/s、斜向封顶、20/30/60/120Hz×3 stage、D-pad、光标隐藏/单 owner、四角/黑边、窗口 resize、短点击、START guard、退出 chord/L1、焦点/断开/休眠、native无指针 |
| `test_viewport`（v1.0） | 6 | 1280×720、1024×768 letterbox、1920×1080、四角/clamp、16:10、窗口 resize、拒绝 stretch |
| `test_launch`（v1.0 + v1.1 save actual） | 11 | x55_run runemu/existing_service 所有权、单实例、退出/恢复、fallback/warnings、null save、**声明≠写档许可**与 verified actual 解锁 |
| `test_extensions`（v1.0） | 4 | 只加 game JSON；同 game 切 3 宿主；新 native adapter/host 不改核心；复用 adapter |
| `test_save_paths`（v1.1） | 15 | 尾斜杠/`.`/`..`/重复斜杠/反斜杠、duplicate/overlap/case_collision、declared vs actual、跨宿主/跨游戏冲突、virtual symlink、NTFS junction 真实 realpath |
| `test_migration`（v1.1） | 5 | v1 内存迁移、migrate-config 输出有效、源不动、非空输出保护、未知版本、幂等/内容保留 |
| `test_lock`（v1.1） | 10 | 正常拿/放锁、同进程互斥、dead stale、父锁阻子、活子锁阻父、**6 进程竞争恰一胜**、崩溃自动释放、孤儿 payload 阻断与恢复、不抢活锁、dead stale 清理 |
| `test_diagnostics`（v1.1） | 10 | diagnose 结构/非法JSON、preflight save_write/管理能力/能力 gaps/活锁、preflight 无副作用、JSONL 日志往返/追加 |
| `test_robustness`（v1.1） | 20 | 重复按钮/轴、NaN/越界、重复 focus/disconnect/suspend、chord 重武装、断开/挂起中断 chord、25连击平衡、崩溃重启、manager close、超宽/竖屏/tiny/odd stage、截断/重复键/错类型/缺目录配置 |
| `test_drafts`（v1.1） | 7 | 76 条、路由计数、移除/新增项、aikagi 2/3→artemis、全为未验证、unknowns/evidence、候选路径与真实来源映射 |
| `test_readonly_audit`（v1.1） | 5 | 命令 allowlist、危险命令拒绝、dry-run、Windows 安全空采集、无 shell/os.system 状态变更、输出文件 |
| `test_cpp_parity`（v1.1） | 3 | Python reference 匹配 24 个共享向量；字段完整/名称唯一；**C++17 实现与共享向量 24/24 一致** |
| `test_cli`（v1.0 + v1.1） | 9 | validate/show/replay/demo/plan + diagnose/paths/preflight/migrate-config、非零错误码 |

## v1.1 重点实测

### 1. 存档路径 / 声明 vs 实际

- `validate`：`schema_version=2`, hosts=3, games=3, resolved_pairs=7, save_roots=6, **verified_save_roots=0**, unverified_save_roots=6, legacy_migrations=0。
- 等价变体 `saves/aikagi-2/artemis-compat/`、`..././...`、`.../x/../...`、`//`、`\` 与另一个宿主的 root 冲突时均报 `duplicate save_root`；父目录 root 报 `overlap save_root`；仅大小写不同报 `case_collision save_root`；跨游戏父/子 root 也报 overlap。
- `save_root_actual` 与声明经尾斜杠/`..` 归一后相等 → verified；actual 是 sibling/父/子 → `declared vs actual inconsistent (mismatch|overlap)`。
- virtual symlink 别名指向同一 root → duplicate；NTFS directory **junction**（本机可创建）使两个路径 realpath 相同 → duplicate；声明通过 junction 指向 actual real target → verified。
- **写档许可**：`aikagi-2/aether` 的声明 root 非空但 actual=null → `start(...,save_write=True)` 抛 ConfigError（“declared alone is not write clearance”）；`preflight --save-write` → `E_SAVE_NOT_VERIFIED`；temp config 填 actual 后解锁成功。
- `save_root=null`（sakuranouta10th/artemis-compat）→ `E_SAVE_UNKNOWN` / 写档前拒绝。

### 2. 跨进程锁

- 4 个同进程独立 manager：m1持锁后 m2 start 抛 `AlreadyRunningError`，m2.active空；m1 finish后 m2可启动。
- 子进程 `hold` 持锁：父进程 start 被拒，holder metadata 的 game/owner/pid/token 与子进程一致；子进程正常退出后父可启动。
- 6 个独立子进程在同一 `wait-until` barrier 后竞争：**exactly 1 winner，5 个 AlreadyRunning 且 holder.pid == winner.pid**。
- 子进程 `os._exit(9)`（未 release）：OS 锁自动释放，`inspect` 显示 stale；父 start 成功并把旧 metadata 记入 `stale_cleared` 与 JSONL 日志。
- 子进程 owner 崩溃但 payload 子进程存活（`os._exit` + 独立 sleep 进程）：父 start 抛 `OrphanSessionError`；`recover_stale_session()` 返回 `payload_still_alive`；杀掉 orphan 后恢复成功再来 start。
- 活锁存在时 `recover_stale()` 抛 `LockBusyError`，子进程 recover 同样失败；不抢锁。
- AuditLog 事件含 ts/pid/game/host/owner/lock_token/payload_pid/stale_cleared/exit_code/governor/focus；追加不覆盖。

### 3. C++ / Python 共享策略向量

`tools/run_cpp_parity.py` 结果（本机 MinGW g++ 16.1.0）：

```
ok=true, cases=24, expected_cases=24, mismatches=[], compile_returncode=0, run_returncode=0
```

覆盖 full_right 20/30/60/120Hz、artemis 1024/超宽、diagonal、below_deadzone、half_stick、cursor 3499/3500ms、short_click_20Hz、artemis click/back、native_tap、start_alone、exit_chord 60/20Hz、L1 triple、start_then_select、native_exit、focus_loss、disconnect、dpad pointer、window resize。Python reference 与 C++ output 均逐字段匹配 expected；无编译器时 C++ 用例 skip，Python 向量仍测试。

### 4. 76 款草案

`drafts/MANIFEST.json`：`total_games=76`；路由计数 Aether35、artemis2、yuris16、renpy12、alicehub4、majiro1、siglus1、mkxp2、mz1、portmaster2；`resource_path_known=67`、`resource_path_unknown=9`；`save_root_known=0`、`save_root_actual_verified=0`；`runtime_host_present_games=37`、`runtime_host_absent_games=39`。包含 `yuris-byoutou-r`，不含 `yuris-holy-maid` / `scan-ons-rpgm`；全部 `draft_unverified`、`save_root* = null`、`unknowns/evidence` 非空。参考 [drafts/SUMMARY.md](../drafts/SUMMARY.md)。

### 5. 配置迁移 / 诊断 / 日志

- 将 bundled config 临时降级为 v1（移除 actual 字段）：`ConfigStore` 读取成功，`legacy_migrations=7`，resolved 仍为 schema2 语义且 `save_root_actual=None`；`migrate-config` 写 7 文件新副本（source 字节完全不变），输出经 ConfigStore 验证；非空目录无 `--overwrite` 拒绝；同目录拒绝；未知 schema3/True 拒绝。
- `diagnose` 对 bundled 报告 ok + 6 条 `W_SAVE_ACTUAL_UNVERIFIED`；截断 JSON → `E_CONFIG_JSON`；preflight 对 save_write→`E_SAVE_NOT_VERIFIED`、native-pad无probe→`E_MANAGEMENT_UNAVAILABLE`、活锁→`E_ALREADY_RUNNING`；preflight 不创建 events/lock files；无 input_sense / 无 games.slice 给 2 条 `W_LIFECYCLE_CAPABILITY`、fallback_adapter_exit=True。
- 只读审计工具在 Windows 的 `--dry-run` 与空采集正常；allowlist 测试：systemctl start/stop/restart、swaymsg exec/workspace、kill、rm、systemd-run、pactl set-*、df含 shell 全部被拒。

### 6. 原 v1.0 关键结果仍通过

- 0.5s 满杆：20/30/60/120Hz × 3 stage → Aether/artemis 全部 **300.0 screen px**；artemis stage 目标 +320/+300/+450 stage px。
- 16% 死区、1.35 曲线、斜向封顶 600、3s 光标隐藏、短点击一对、退出 chord 0.6s一次、L1三键取消、焦点/断开/休眠释放+neutral，全部保留通过（详见 `test_input_policy` 19项）。
- 扩展：只加 game JSON；新 native adapter/host 不改 core；同 game 切3 host save_root隔离仍通过。

## 明确没有验证的

- **没有连接 X55、没有启动 WSL、没有运行实机只读审计、没有安装/执行临时入口**；`rocknix_readonly_audit.py` 仅本地 `--dry-run` 与静态 allowlist 测试，未在真实 ROCKNIX 上运行。
- 真实系统：ES/entries 的当前哈希、进程/cgroup、games.slice、input_sense/L1、Sway/Wayland/SDL、休眠冻结、audio、真实手柄/焦点、真实帧率/延迟/短点击、真实系统鼠标加速。
- `save_root_actual` 全部未观测；草案 resource 全是本地候选/未知；没有原生 SAVE 写档实验。
- 真实 `x55-run`、真实 systemd scope/kill 接线、真实 payload PID/进程组管理、真实 C++/Python host 绑定（Aether/artc/Ren'Py/YU 等）。
- 锁只保护经平台 `LaunchManager` 的启动；外部旧入口直接启动不持锁，这是已记录的边界而非“已覆盖所有启动路径”。
- 以上均为离线模拟/本地编译/本地临时目录结果，不能当作实机验收。
