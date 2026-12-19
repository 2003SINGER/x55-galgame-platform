# 实机接入说明（后续阶段；本轮未执行）

> 本轮只交付 Windows 离线原型。本文是 X55 / WSL 空闲后，把 `x55-platform-v1` 的接口落到实际启动器、适配器和系统能力上的操作说明。**不要在没有只读核查/临时入口试验前改生产。**
>
> 依据：[platform-plan.md](../../pad-v1/platform-plan.md) 的“实验顺序”和第 2–4 步，以及 [ROCKNIX 输入架构审查](../../summer-diagnose/rocknix-input-review-20261220/ROCKNIX-X55-input-architecture-review.md)。

## 1. 先决条件和停点

1. 等第二条鱼释放 X55，第三条鱼释放 WSL；不要抢占。
2. 先做**只读核查**（不要改）：
   - 当前 ES 的 `es_systems.cfg` 实际命令（x55ports 是否 `/bin/sh %ROM%`）；
   - 对至少 Aether、独立 Artemis、Ren'Py 各跑一次：实际游戏 PID、助手 PID、`/proc/<pid>/cgroup`、`/tmp/.process-kill-data` 是否存在及内容；`systemctl status games.slice`；`swaymsg -t get_tree`；
   - 按 ROCKNIX `input_sense` 的 L1+SELECT+START 看它能否识别；记录日志/进程是否退出；
   - 休眠前后（fake-suspend）确认 games.slice 冻结、voice/audio、输入 grab 的行为；
   - 文件哈希：当前 `/storage/x55-port-tests/pad-v1`、`yuris-x55-ab-20261220`、`artemis-compat`、`renpy-batch` 与本轮对照的上游/本地副本是否一致。
3. 把“已接管/缺失/未知”逐项写进核查记录后，才开始临时入口试验。
4. 只先试 **一个裸启动游戏**，使用**临时 entry**；不覆盖生产 entry，不写正式存档。

> **v1.1 准备**：实机只读审计命令、临时入口具体流程与验收门见 [REAL_DEVICE_PLAN.md](REAL_DEVICE_PLAN.md)；公共策略 C++ 头与共享向量见 [POLICY_PARITY.md](POLICY_PARITY.md)；save_root 与 actual 的实机核实要求见 [SAVE_PATH_MODEL.md](SAVE_PATH_MODEL.md)；跨进程锁见 [SINGLE_INSTANCE_LOCK.md](SINGLE_INSTANCE_LOCK.md)。本文件仍为未来接入清单，本轮未执行。

## 2. 当前代码到真实宿主的对应关系

| 原型元素 | 真实落地对象 | 本轮未实现的部分 |
|---|---|---|
| `config/defaults.json` | 平台默认参数（固定 JSON 随平台发布） | 从实机标定后再改初值 |
| `hosts/aether.json` | Aether/host 能力配置 | 将 aether-pad 的 hardcoded 键/参数改为读取这份配置 |
| `hosts/artemis-compat.json` | artemis-compat/host 能力配置 | 将 host_drive 的硬编码表/速度/光标语义改为读取配置 |
| `hosts/native-pad.json` | 原生手柄宿主（未来 Ren'Py/其他） | 实机 native 映射/退出绑定 |
| `hosts/*.json.lifecycle` | 选择管理方：runemu/existing_service/x55_run | `x55-run` 真实 wrapper（只在迁移阶段实现） |
| `bindings` | 方向盘操作→该宿主原生输入 | 每个游戏原生机键的确认，不许猜 |
| `ResolvedConfig.document` | 一个游戏在某宿主上的参数快照 | 生成兼容入口脚本/诊断输出 |
| `LaunchManager` 的 decision | 启动前所有权识别 | 真实 capability probe（读 systemd/cgroup/ES/日志） |
| `InputCore` | 所有宿主的共同行为（C++ 与 Python 各一份实现） | C++ 绑定/共享头或 ABI；Python 共享模块 |
| `aether-sim` 事件 | Aether 引擎指针 / 键事件 | 修改 `aether_direct.cpp` 接 `X55_INPUT...` 配置 |
| `artemis-sim` 事件 | `host_drive.cpp` 的 pointer/stage ClickAt、onpush | 替换固定速度/轮询 |
| `native-pad-sim` 事件 | SDL GameController/Chromium Gamepad API 逻辑 | 仅做退出/焦点/流程接线，不加载虚拟鼠标 |
| `system-pointer-sim` | uinput 相对系统指针（YU-RIS/Alice/Siglus 一类） | 从各 helper 抽公共 Python core |

## 3. 适配器实现清单

### 3.1 Aether（internal_pointer，host cursor）

现有 `pad-v1/aether_direct.cpp` 已有：内部 `cur_x/cur_y`、pointer events、`key`、host 12×12 cursor、3s 隐藏、controller 轮询、SELECT+START 退出与部分 profile。改为：

- 从 resolved config 读取 `pointer.*`, `cursor.hide_after_ms`, `bindings`, `exit.*`，不要硬编码 600/6000/3s。
- `InputCore` 的 C++ 等价实现可直接复用当前坐标积分与 `send_ptr`：`pointer_move(screen)` 用内部坐标；`pointer_button` → `ENGINE_INPUT_EVENT_POINTER_*`；`key` → `send_key`；`native` → key/规范；`exit_request` → 向 launcher 发正常退出请求（或通过 SIGTERM/host hook）。
- 将 controller 消费统一到同一份公共策略：Aether 已经用 SDL GameController，可直接事件驱动；移除 `case 6` 的 right-click? v1 标准 START 是原生操作，Aether host 配置在未确认游戏专用键前可暂用 `pointer_right` 作为 native START；**不要在核心中保留任何游戏目录名/硬编码 save/load 判断**。
- 光标：owner=host，保留自绘 12×12；确保 `(source, emit)` 去重/失焦 up；`SDL_TOUCH_MOUSE_EVENTS` 按平台统一（当前 Aether 未启用 touch→mouse，需确认是否要一致）。
- 退出：先保留旧 SELECT+START 作 fallback；x55-run 接入后由 `exit_request→signal` 统一，移除/禁用重复的 engine chord 时要一次只留一个 owner（配置 `exit.normal_chord` 可控制）。

### 3.2 独立 Artemis（internal_pointer，game cursor）

现有 `host_drive.cpp` 关键改动：

- 移除固定 `kPadSpeed=520`、`deadzone=.15`：从 resolved config 取 pointer 设置；核心以 `screen px/s` 输出，适配器按 `stageSpeed = 600 / sdl_scale` 积分或直接消费来自共享 C++ core 的屏幕 delta 再乘 `1/sdl_scale`。
- 把指针运算改用共享 InputCore 语义：径向0.16/1.35/600 screen px/s；D-pad 按 host 的 `dpad_mode`；失焦/断开 gate 不能继续发 ClickAt。
- 鼠标点击：**不要只用 `SDL_GetMouseState` 当前态**（会吞短点击）；使用 SDL 事件队列（MOUSEBUTTONDOWN/UP）或按下锁存状态；一次 down/up 只发一次 `ClickAt`；避免默认双击。
- 键映射：从 host/game config 读，不硬编码 `{27,8,38,115,39}`。Sakura 的 `QLOAD=0x74`、`QSAVE=0x73`、`SAVE=0x75`、`LOAD=0x76` 等必须按游戏 profile 验证；**不再猜测**。
- 光标：当前 host 不绘制，v1 参考配置 owner=game（如果实机确认游戏自身画光标）；否则改为 owner=host，宿主绘制一笔 12×12；验证绝不双光标。
- 退出：当前 SELECT+START ≥0.6s break；接入系统后由 `exit_method`/launch owner 决定，保留 fallback 时注意和 `input_sense` L1+... 不并发。

### 3.3 Native 手柄宿主（Ren'Py / 未来原生引擎）

- 不创建 uinput pointer、不加载虚拟鼠标、不改光标。
- 使用 SDL GameController/Chromium Gamepad API 原生映射；InputCore 只处理**动作级**确认/返回/退出与焦点/连接状态。
- Ren'Py：保留 `zz_x55_controls.rpy` 的原生映射与 `QuickSave/QuickLoad`；统一后只把 `SELECT+START` 退出交给系统/启动器（避免 `pad_quit.py` 与全局热键双发），保留退出 fallback 直到系统链验证。`systemd-run` 要补 `games.slice` 或确认实际 slice，不要重复创建 scope。
- `lifecycle` 若为 `existing_service`：必须在 capability probe 中找到 unit；不要另起 x55-run；当前未证实 unit 是否在 games.slice，迁移前需只读检查。
- 对照验证：`aikagi-2/native-pad` 或 `cleavage` 负对照，确认不加载虚拟鼠标、不改公共逻辑。

### 3.4 system_pointer 宿主（YU-RIS / AliceHub / Majiro / Siglus 等）

- 推荐长期方案：把各 Python helper 的 `find_gamepad`/`FocusWatch`/`speed`/`uinput` 声明合并成一份 `x55_input_core`（Python），配置从 `hosts/*.json` 取；`Pointer` 输出与现在一致但改为时间基准 `600 screen px/s * dt`。
- 不要直接使用 `11 px/16ms` 的固定步长（当前实测约687.5 screen px/s）；不要把 D-pad 与摇杆相加超过封顶；不要各写一份 focus 订阅。
- 对于最终仅依赖系统指针的宿主（无内部指针、无引擎坐标要求）可评估 `system-pointer-sim` 所代表的相对 uinput；但 **不要** 把它做成全局常驻服务；每个 session 的 helper 仍可，或由 `x55-run` 启动。
- YU-RIS 的 `yu-cli` Vulkan 窗口与 uinput 指针经 Sway 到达；短点击由 Wayland/SDL事件驱动，需确保按下/抬起成对。

### 3.5 runemu / PortMaster 与未来引擎

- `lifecycle=runemu` 的入口（PortMaster 2 个）保持原有 `runemu.sh` 调用；平台只读取配置并承认外部管理，不能另外加入 `x55-run`、写 `/tmp/.process-kill-data`、重复设置 governor。
- 新引擎若自带 systemd unit：先声明 `lifecycle=existing_service` + `service_unit`，用 probe 确认真实存在；没有则不要假装已知，后续要么改造为 x55_run，要么补齐服务。
- 新引擎若裸启动（Aether/artc/YU-RIS 等）：用 `x55-run`，优先复用 ROCKNIX 的 `games.slice` + `set_kill` 语义；这需要先在设备只读核查并写真实 wrapper（本轮不写）。

## 4. 真实 `x55-run` 的目标（后续实现，不属本轮）

建议流程（同时避免和系统能力重复）：

```text
entry(临时/生成) → x55-run <game_id> [host_id]
  resolve config (offline loader port to device)
  probe capabilities (runemu? active game? games.slice? input_sense? existing_service?)
  if lifecycle != x55_run: refuse to take over; report owner
  if any active game: exit nonzero, message; NEVER kill previous
  if save_write and save_root_actual is not verified (or declared/actual inconsistent): refuse
  acquire cross-process session lock (active-session.lock + sidecar; payload_pid = real engine PID)
  if lock busy or orphan payload alive: refuse, report holder, never kill
  systemd-run --scope --slice=games.slice ... (or -- property), capture PID
  set_kill set "<engine process name>" (write /tmp/.process-kill-data)
  save original CPU governor; performance/GPU as ROCKNIX helpers do
  set env (PULSE_SERVER, SDL_AUDIODRIVER, etc), start session input adapter if needed
  wait for window/focus via Sway; do not spawn extra WM
  wait for process
  on normal exit request: graceful signal already delivered by adapter; wait ≤ grace; then escalate
  finally: restore CPU/GPU governor exactly; remove kill data; return ES focus; exit code normalized
```

**必须遵守**：

- 不通过 `pkill -f`/`killall` 顺带杀掉同名其他游戏/服务作常规退出；已有 x55 launchers 的“旧 PID 单实例守卫”只用于迁移前的最后手段；路线是“二次启动拒绝”。
- 不改写 `/tmp/.process-kill-data` 的系统共享记录；只能以标准 `set_kill` 方式管理自己的 session，或由 runemu 自己管理。
- 只在 `x55_run` 内加入 `games.slice`；runemu 的已建 scope 不再加第二层。
- 退出请求的 `SIGTERM` 优雅期限、SIGKILL 升级与 `runemu.sh` 的 137/143 clean 分类一致；ES playtime/退出码需对齐。
- 实机 `x55-run` 的 launch 参数、环境、字体、渲染库路径要从现有 launcher 抽出来成为 host 配置/平台常量，不复制整个脚本。

## 5. 设备上标定与实机验收（待掌机空闲）

1. **只读审计表**：每路线填实际 ES 命令、launcher、游戏/助手 PID、cgroup、kill 登记、休眠前后状态；用 `sd` 记录哈希。
2. **临时入口**只选一个裸启动游戏（建议 Aether《樱之刻》或 artemis 樱之刻），不要直接改生产 x55ports entry；保留原 entry 供回退。
3. **输入对照**：用与离线相同的事件序列回放到真实设备（可以延用已有 X55 `/tmp/x55_input_inject.py` 写 InputPlumber 虚拟 DS5 节点，或 UI 自动测试；不要碰 WSL/X55，直到允许）；记录实际屏幕位移和帧时间戳。因为帧率/调度不同，允许 ±2px 的离线测试目标在实机需要按实际帧时间采样重算（步进误差不应超1-2帧×速度）。
4. **二次确认 vs 吞点击**：临时在输入层/适配器加 QA trace 记录生成的 down/up/click 次数与时间；对同一按钮 20 次试验。若生成1 down/1 up但游戏没响应→UI 需要 hover/确认；若生成数少→适配器轮询丢点击，修事件驱动。
5. **休眠**：验证游戏在 `games.slice` 内、fake-suspend 冻结、恢复后不推进剧情、无 stuck keys、音量/输入恢复；验证 exit 后 governor 回原值、ES 恢复、无残留。
6. **存档隔离**：所有测试用临时 save_root/actual 或临时副本；对于 `save_root=null` 或 `save_root_actual=null` 的 host 不做写档；正式存档备份后再验证切换 host 不混档；不要在本轮离线原型的 `save_root` 值上直接写设备正式目录。实测写入路径后填 `save_root_actual` 且 canonical 与声明一致。
7. **单实例/锁**：真实 x55-run 在启动任何进程前获取 `CrossProcessLock`（或移植同等 OS 锁），传真实引擎 payload PID；退出/崩溃/孤儿按 SINGLE_INSTANCE_LOCK 处理；入口统一后所有路径都须经过它，旧脚本直启不持锁的边界需明确关闭或审计。
7. 所有实机结果、错误、回滚写回 HANDOFF 和本目录 docs/TEST_RESULTS 或新 `REAL_DEVICE_RESULTS.md`；未验证项保持未验证。

## 6. 检查用命令（未来实机，只读）

概念上（本线程不执行）：

```text
cat /storage/.config/emulationstation/es_systems.cfg
cat /proc/<pid>/cgroup
cat /tmp/.process-kill-data
systemctl status games.slice
swaymsg -t get_tree
journalctl -b -u input.service -u rocknix-fake-suspend -u sway
```

**不要**在只读核查之前写 `/tmp/.process-kill-data` 或 `systemctl` 操作 games.slice；会干扰第二/三条线。

## 7. 本轮不包含的真实集成

- 真正 `x55-run` 可执行/ shell 脚本、ES entry 生成器、systemd scope/kill 接线；
- 真正 C++/Python 适配器绑定到现有 aether-pad / host_drive / helper；
- 真实 InputPlumber/SDL/Sway 设备探测、焦点事件订阅；
- 真实休眠、音量、音频初始化、GPU/scaler；
- 生产配置替换或任何 X55 写入。

待本轮 Windows 原型审查/合并后，再按 `MIGRATION.md` 和 `ROLLBACK.md` 进入 Temporary-entry 试验。
