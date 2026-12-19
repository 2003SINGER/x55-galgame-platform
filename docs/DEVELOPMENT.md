# 开发说明 — X55 Platform v1 离线参考原型

本文说明代码如何满足 [platform-plan.md](../../pad-v1/platform-plan.md) 的职责、配置接口、事件语义和验收。参数是 v1 初值，实机后可调。

> **v1.1 增补**：新增 `paths.py`（save_root 规范化/重叠/symlink/actual）、`locking.py`（跨进程锁+孤儿）、`audit.py`、`diagnostics.py`、共享 C++ 策略与向量、76 款草案、只读审计工具。总体见 [V1_1_ENGINEERING.md](V1_1_ENGINEERING.md)，细节见 [SAVE_PATH_MODEL.md](SAVE_PATH_MODEL.md)、[SINGLE_INSTANCE_LOCK.md](SINGLE_INSTANCE_LOCK.md)、[POLICY_PARITY.md](POLICY_PARITY.md)、[REAL_DEVICE_PLAN.md](REAL_DEVICE_PLAN.md)。下文仍适用，v1.1 更新处已标注。

## 1. 分层与模块契约

```text
config/*.json  ──▶  ConfigStore / ResolvedConfig  ──▶  InputCore  ──▶  Adapter (host)
                           │                               │
                           └──────────────▶ LaunchManager ─┘（离线所有权决策）
                                              ▲
                                      Replay (virtual clock)
```

| 模块 | 职责 | 不负责 |
|---|---|---|
| `config.py` | 读 UTF-8 JSON、schema_version、三级深合并（对象合并/数组替换）、跨文件 ID/宿主/适配器/光标/存档隔离校验、`ResolvedConfig` | 不执行配置里的任何内容；不存游戏菜单/剧情 |
| `viewport.py` | 1280×720 输出的 `contain` viewport、黑边、screen↔stage、clamp/resize | 不做渲染；不写画面 |
| `input_core.py` | 摇杆曲线、指针、光标3s隐藏、单击/组合键、失焦/断开/休眠、neutral 门控、emit 去重 | 不决定宿主用什么坐标/发送方式（adapter 负责） |
| `adapters.py` | 将 host-neutral 事件映射到对应宿主的事件词汇；坐标空间转换；host cursor 标记 | 不重造游戏菜单、不启动游戏、不读真实设备 |
| `launch.py` | 识别 lifecycle 与系统能力，指定唯一管理方；离线启动/单实例/退出/恢复模拟 | 本轮不真的启动进程、不写 `/tmp/.process-kill-data`、不调 systemctl |
| `replay.py` | 虚拟时钟事件回放；在帧间也按精确时间处理离散输入；帧 tick 积分连续摇杆 | 不真实录像/不读真实设备 |
| `paths.py` (v1.1) | save_root/actual 规范化、大小写、重叠、virtual symlink/realpath 身份比较 | 不写真实存档；不猜测路径 |
| `locking.py` (v1.1) | OS 文件锁 + sidecar + 并发/崩溃/孤儿检测与恢复 | 不杀进程；只保护经平台启动的路径 |
| `audit.py` (v1.1) | JSONL 日志追加 | 不记录真实命令；不替代实机审计 |
| `diagnostics.py` (v1.1) | `diagnose`/`preflight` 结构化检查 | 不启动、不抢锁、不写日志 |
| `cli.py` | validate/show/replay/demo/plan + diagnose/paths/preflight/migrate-config | 不自动修改配置 |

**扩展原则**：公共行为只在 `defaults.json` + `InputCore` + `Viewport` 一份；宿主差异放 `config/hosts`；个别游戏例外放 `config/games/<game_id>.json.hosts[host_id].overrides`；每个宿主只写一个 adapter 类。不得按游戏复制核心。

## 2. 配置模型（schema_version = 2；v1 可读并迁移）

### 2.1 装载与继承

```
defaults.json
  + hosts/<host_id>.json
  + games/<game_id>.json.hosts[host_id].overrides
= ResolvedConfig.document
+ 顶层注入 resource_path / save_root / save_root_actual / game_id / host_id
```

- 深合并：`dict` 递归；`list` 和标量整体替换（例如 `exit.chord`、`bindings`、`display.stage_size` 都以子配置整体覆盖）。
- 默认值在 `defaults.json`：`pointer.max_speed_px_s=600`、`deadzone=0.16`、`curve_exponent=1.35`、`dpad_speed_ratio=0.75`、`cursor.hide_after_ms=3000`、`exit.hold_ms=600`、`exit.chord=[select,start]`、`exit.emergency_chord=[l1,select,start]`、`lifecycle.grace_seconds=5` 等。
- `overrides` 不得改动 host 所有字段：`host_id`、`adapter_id`、`lifecycle`、`input_mode`、`exit_method`、`service_unit`、`schema_version`。因此“换引擎”必须换 `hosts` 条目，不会偷偷在游戏 override 里换宿主。
- 名称 **必须**匹配文件名：`host_id` == `hosts/<host_id>.json` 词干，`game_id` == `games/<game_id>.json` 词干；重复 ID、同名 ID、缺失宿主均拒绝。`path.stem` 不符会报错；重复 ID 在文件重复时先报 `duplicate host_id/game_id`。

### 2.2 必填项

- 所有文件：`schema_version` 必须是普通整数；当前 **2**，兼容读取 **1** 并在内存迁移为 v2（game.hosts 补 `save_root_actual:null`，记录 `store.migrations`）；未知值（3、bool）拒绝。`migrate-config` 可把 v1 写成新的 v2 目录（源不动）。
- host（合并 defaults 后）：`host_id`、`adapter_id`、`lifecycle`、`input_mode`、`exit_method`、`display.stage_size`、`display.fit`、`pointer.*`、`cursor.owner/hide_after_ms/shape`、`input.dpad_mode`、`input.focus/disconnect/suspend`、`exit.chord/hold_ms/emergency_chord/normal_chord`、`bindings`。
- game：`game_id`、`default_host`、`hosts`（每个 host 条目有 `resource_path`、`save_root`（声明）、`save_root_actual`（v2，可为 null=未观测）、可选 `overrides`）。`default_host` 必须在 `hosts` 中有条目；所有 host 必须在 `config/hosts` 中存在。
- `lifecycle ∈ {runemu, existing_service, x55_run}`；`input_mode ∈ {internal_pointer, system_pointer, native}`；`exit_method ∈ {sigterm, native_quit, system_hotkey}`。
  - `runemu` ⇔ `exit_method=system_hotkey`，且该 host 的 `exit.normal_chord` 必须 `false`（否则系统+适配器有两套退出发送方）。
  - 非 system_hotkey 的适配器退出必须 `normal_chord=true`。
  - `existing_service` 必须有非空 `service_unit`。

### 2.3 安全/一致性校验要点（均有用例）

- **配置不决定可执行文件**：递归禁止键（大小写不敏感）：`executable`, `exec`, `exe`, `command(s)`, `argv`, `program`, `binary`, `shell`, `shell_command`, `launch_command`, `script`, `script_path`, `launcher`, `path_to_exec`, `run_command`。`adapter_id` 仅可指向代码已注册的 adapter。
- **重复发送方**：
  - `bindings` 中 `action` 唯一、`source` 唯一；`select` 和 `l1` 为组合键保留，不能作为普通绑定源；`action` 不能叫 `exit/quit/system_exit`；
  - `system_hotkey` + `normal_chord=true` 拒绝（同一路径双发送者）；
  - `native` input 不能 `emit pointer_*`（也不允许 cursor owner host/game/system）。
- **光标单一所有者**：native→`none`；internal_pointer→`host|game`；system_pointer→`system|game`；`owner=host` 要求 adapter `supports_host_cursor=True`；artemis-compat 这类不画光标的宿主用 `game`。
- **数字/枚举**：deadzone∈[0,1)，curve_exponent>0，max_speed>0，dpad_ratio∈[0,1]，hide_after_ms≥0，hold_ms>0，stage_size 两个正整数，fit=`contain`。
- **存档（v1.1 更新；详见 SAVE_PATH_MODEL.md）**：`save_root` 是声明，`save_root_actual` 是实际观测；`save_root_actual` 非 null 且与声明 canonical 一致才 `save_root_verified=True`。所有非空 declared/actual 身份跨 game/host 两两比较：duplicate/overlap/case_collision → ConfigError；比较前归一尾斜杠/`./`..`/重复斜杠/反斜杠，并支持 symlink/realpath/virtual alias。`require_save_root()` 只查声明；写档硬门禁用 `require_verified_save_root()`；`save_write=True`/`preflight --save-write` 在声明非空但 actual=null 时也拒绝（`E_SAVE_NOT_VERIFIED`）。

### 2.4 当前示例配置

- hosts：`aether`（x55_run, internal_pointer, host cursor），`artemis-compat`（x55_run, internal_pointer, game cursor, dpad pointer），`native-pad`（existing_service, native, no cursor, service_unit `x55-native-game.service`）。
- games：`aikagi-2`（default artemis-compat，另有 aether/native-pad，三个隔离 save_root），`sakuranotoki`（aether default，artemis stage1920×1080），`sakuranouta10th`（aether default，artemis save_root null）。
- 示例里的 `resource_path` 是设备路径风格的数据引用，只是数据；本轮不会访问。`save_root` 是逻辑隔离键；全部 `save_root_actual=null`（未实机观测），不是已核实生产路径。

## 3. 输入策略状态机

### 3.1 指针数学

给定归一化轴 `(lx, ly)`（clamp 到 [-1,1]）：

```
mag = hypot(lx, ly)
if mag >= deadzone:
    norm = min(1, (mag - deadzone)/(1 - deadzone))
    strength = norm ** curve_exponent
    v += (lx/mag, ly/mag) * strength
# D-pad pointer mode adds a digital unit vector * dpad_speed_ratio
if hypot(v) > 1: v /= hypot(v)
delta_screen = v * max_speed_px_s * dt_s
```

- 径向死区：斜向的合成幅度同样进死区；斜向速度封顶 600 screen px/s；D-pad+模拟量不能相加超过封顶。
- 内部指针存 **screen 坐标**；`Position` 在 viewport 内 clamp。`pointer_left/right` 点击附加当前屏幕位置。
- Adapter 目标坐标：
  - `aether-sim` `pointer_space=screen`：直接传屏幕坐标；
  - `artemis-sim` `pointer_space=stage`：`stage = (screen - viewport.origin)/scale`，`scale = min(outW/stageW, outH/stageH)`；1024×768 => viewport (160,0,960,720)，scale .9375；
  - `system-pointer-sim`：记录相对 screen delta（未来系统 uinput 光标参考）。

### 3.2 光标

- `cursor.owner=host` 时 core 只向 adapter 发 `cursor_state(visible,x,y)`；`BaseSimAdapter.cursor_state` 只在 `supports_host_cursor` 且 owner=host 时记录。Aether adapter 支持；artemis/native 不画。
- 光标在成功移动屏幕位置或 pointer button 按下时显示；若 `(now - last_activity) >= hide_after_ms` 则隐藏。点击不产生移动也算活动（显示）。焦点丢失/suspend→隐藏。
- 3秒初值来自 `defaults.json`；可在 host/game 覆盖（`cursor.hide_after_ms`）。`cursor.shape` 仅数据，示例 `square_12`，实际绘制参数后续实机适配。

### 3.3 按键绑定、点击、START 保护

`bindings` 是数组（非映射，便于校验“同一 action 只能一个 source”）：

```json
{"action":"confirm","source":"a","emit":"pointer_left"}
```

- `emit` 词汇：
  - `pointer_left` → adapter.pointer_button(0, down, x, y)
  - `pointer_right` → adapter.pointer_button(1, down, x, y)
  - `key:0x1b` → adapter.key(code, down)
  - `native:confirm` → adapter.native("confirm", down)
- A/B 分别绑定为 confirm/back；各 host 配置决定具体 emit。原生手柄 host 全部用 `native:*`。
- **一次物理按下/抬起**：`button_down(source)` 立即 `emit_down`，`button_up` 立即 `emit_up` 并清 active。事件按精确时间处理，不受模拟帧率影响 → 20ms 点击在20Hz下也不丢（`tests/test_input_policy.py::test_click_is_exactly_one_down_up_pair...`）。
- **emit 引用计数**：不同 action 绑定同一 emit（如 Aether 的 back/START 都发 `pointer_right`）时用 `_emit_refs` 计数，避免两个同时持有时重复发 down；释放时仅在计数为0才 up。
- **START 保护**：START 不立即发普通绑定。按下 START 记录 pending；如果中途 SELECT 或 L1 按下，这次 START 就标成 guarded，松开时不再发单键；如果 START 单独按下并松开（无 SELECT/L1），松开时补发一对 down/up。这样保证 SELECT+START 组合期间不会泄漏 START 的原生操作（如右键/菜单），也保证正常 START 单击仍到游戏（仅触发时机在 release；这属于 v1 初值，实机可按游戏调）。
- **点击 vs 二次确认**：核心不做默认双击，不替游戏自动确认。若游戏 UI 本来要求 hover 后二次点击，需在实机按 UI 行为验收，不能用“第一下没反应”直接判断输入层丢失（TEST_RESULTS 的证据指标要求同时记录适配层发出的 down/up 计数）。

### 3.4 退出组合键

- `exit.chord=[select,start]`，`hold_ms=600`。按下组合时记录 `_chord_started_at`；每次 `advance` 后检查 `elapsed >= hold_ms`；一旦达到，`_exit_fired=True`，`adapter.exit_request("normal_chord")` 恰好一次；在松开组合之前不会再次触发（需要新按下才可再触发）。
- 组合候选期间（SELECT 或 L1 按住）普通绑定不下发；START 被 guard。
- **紧急保留**：`emergency_chord=[l1,select,start]`。当三键重叠且 active 时：`adapter.system_emergency(["l1","select","start"])` 只报告一次；`_exit_canceled=True` 取消适配器退出，直到这轮 select/start 全部松开才重置。此时平台不向系统发任何东西；由 ROCKNIX `input_sense` 负责（真实集成需 x55-run/runemu 登记目标，否则系统热键不认识进程——见架构报告）。
- `exit.normal_chord` 由 host/game 配置决定是否启用适配器退出；`system_hotkey` host 必须设 false 以避免双重发送。
- 组合键与普通 START 单键的边界：
  - SELECT→START 顺序：START 按下被 guard；不发右键/click；0.6s 发退出；松开后不再补 START。
  - START→SELECT 顺序（100ms 后按 SELECT）：SELECT 按下把 pending START 标 guarded；仍发退出；松开发一次；不泄漏 START。
  - 短于 0.6s：不发退出，也不泄漏单键。
  - 单独 START（无 SELECT/L1）：release 时一对普通 START（Aether 为右键），不触发退出。

### 3.5 焦点 / 断开 / 休眠 / neutral 门控

- 默认 `require_neutral_on_refocus`, `...reconnect`, `...resume` 均 true。
- `set_focus(false)`：`_release_all("focus_lost")`→对每个处于按下状态的 emit 发 up（pointer key/native 全部）；清 `_emit_refs`/`_active_sources`；隐藏 cursor；清 START pending、取消退出组合；`_blocked=True`。之后 `active=False`，不处理任何普通按键/摇杆；仍记录实体 buttons/axes 状态以判断 neutral。
- `set_focus(true)`：若当前仍有按键或 |axis|≥0.02，`_blocked=True`；直到 `advance()` 看到所有 buttons 空且模拟轴回中，才解除。回焦后的首个有效动作必须是在 neutral 之后的新变化。
- `set_connected(false)`：`_release_all("disconnected")`，`_blocked=True`，**保留最后 observed 实体状态**；重新连接时如果仍非 neutral 会 blocked；真实设备重连后应先有空状态/释放事件，测试可显式发轴0/up 再解除。断开期间不再注入。
- `set_suspended(true)`：`_release_all("suspended")`，`_blocked=True`；恢复后同样要 neutral。该层是应用侧防护，不代替 ROCKNIX `rocknix-fake-suspend` 的 games.slice/thaw。
- neutral 阈值 `NEUTRAL_EPS=0.02`；buttons 必须为空（含 dpad/select/l1）。
- 所有 `_release_all` 释放的事件使用当前指针位置；若 pointer button 被释放，在失焦时也保证发送 up，游戏不会认为鼠标键一直按住。

### 3.6 D-pad 与模式

- `input.dpad_mode=native_nav`：方向键通过 bindings（如 Aether 的 `native:dpad_*` → 引擎方向键；native-pad 的 `native:dpad_*`）；不移动指针。
- `input.dpad_mode=pointer`：仅非 native；D-pad 方向向量按 `dpad_speed_ratio`（0.75）叠加到指针，对 1024×768 artemis 0.5s 应为 225 screen px（测试）。
- `input_mode=native` 时 `dpad_mode=pointer` 被配置校验拒绝。

## 4. Adaptor 接口（实现真实宿主时对照）

`BaseSimAdapter` 方法（input core 只调用这些）：

| 方法 | 语义 |
|---|---|
| `pointer_move(screen_x, screen_y)` | 鼠标在屏幕坐标移动；adapter 按 `pointer_space` 转换（Aether 直接用；artemis 转 stage；system-pointer 记录相对 delta） |
| `pointer_button(button, down, screen_x, screen_y)` | 0=左键，1=右键；adapter 转成引擎 pointer click / Lua ClickAt / uinput mouse button / 不适用（native） |
| `key(code, down)` | 原生 Windows/Linux 键码；Aether 的 X/Y、artemis onpush 键等 |
| `native(action, down)` | 原生手柄逻辑动作 confirm/cancel/start/dpad_*/hide/history 等；native adapter 只走这里 |
| `exit_request(reason)` | 收到正常退出请求（核心已计时） |
| `system_emergency(buttons)` | 观察三键重叠被系统保留；应用不得注入 |
| `cursor_state(visible, x, y)` | 只在 owner=host 的 adapter 被调用；决定是否 host 绘制 |
| `viewport` | adapter 持 `Viewport`；window/stage resize 会同步更新 |

`NativePadSimAdapter.pointer_move/pointer_button` 直接 `raise RuntimeError`，作为“native 模式绝不加载虚拟鼠标”的硬断言。Aether/artemis 的 `pointer_space` 分别是 screen/stage。

## 5. 回放与时间语义

`replay(resolved, timeline, duration_ms, hz)`：

- `Timeline` 事件：`axis(t,lx,ly)`, `button(t,source,down)` / `press/release`, `focus`, `connected`, `suspended`, `stage(t,w,h[,screen])`, `window(t,w,h)`。
- 事件排序按时间稳定；同一时间点先处理**到该时刻的帧区间积分**，再应用事件；因此 axis 从0到500ms exactly 500ms 积分，20/30/60/120Hz 全为300px（误差<0.01）。
- frame tick 用 `1000/hz` ms；离散事件（button/focus/connect/window）在精确时间处理，不依赖 tick 拍点；因此短点击在低帧率下仍可被测到（模拟输入层事件队列/宿主轮询前的目标实现）。
- 输入位于两个 tick 之间时：连续摇杆只按 tick 积分（符合渲染循环采样），离散 tap 立即合成事件；这使测试能区分“采样率导致的丢失”与“事件层丢失”。
- 回放 `ReplayResult` 暴露 `adapter.events`（含 pointer target/screen、pointer_button、key、native、exit_request、system_emergency、host_cursor_events）、`core.pointer`、`core.cursor_visible`、`core.blocked`、`core.exit_request_count`、`ticks`。

## 6. 离线启动管理模型

`LaunchPlan` 字段：`management_owner`、`use_x55_run`、`joins_games_slice`、`registers_kill_data`、`system_hotkey_available`、`adapter_normal_exit_required`、`fallback_adapter_exit`、`save_root`、`save_root_actual`、`save_root_verified`、`warnings`。

- **Capability probe**（`SystemCapabilities`）仅作为只读模拟输入：`runemu_available`、`games_slice_available`、`input_sense_available`、`existing_services`（unit名集合）。本轮没有真实探测实现。
- `lifecycle=runemu`：不创建 x55-run，不写 kill data，不设性能（由 runemu/system 负责）；`fallback_adapter_exit=False`；缺 `runemu_available` 报 `ManagementUnavailableError`；`games_slice_available=False` 或 `input_sense_available=False` 只 warning，不静默另接管。
- `existing_service`：要求 `service_unit` 在 probe 的集合里，否则拒绝；`management_owner=existing_service:<unit>`，`joins_games_slice=None`，warnings 提醒独立 systemd unit 可能不在 games.slice（与架构报告中的风险对应）。`start` 得到 `external=True`，不改 governor/slice/kill/focus。
- `x55_run`：`use_x55_run=True`；`joins_games_slice=caps.games_slice_available`；`registers_kill_data=caps.input_sense_available`；`system_hotkey_available` 同前；`fallback_adapter_exit=not caps.input_sense_available`（系统能力未验证时保留适配器退出路径）。没有 games.slice 或 input_sense 时在 warnings 中显式写明，不假装已接管。
- `start`：
  - 若已有任何 active session → `AlreadyRunningError`（不杀旧进程；不同 game 也拒绝，安全优先）。
  - v1.1：`CrossProcessLock.acquire()` 在改动内存状态前拿到 `<lock_dir>/active-session.lock` 并写 sidecar；拿不到 → `AlreadyRunningError(holder)`；孤儿 payload 存活 → `OrphanSessionError`；不杀旧进程。详见 [SINGLE_INSTANCE_LOCK.md](SINGLE_INSTANCE_LOCK.md)。
  - `save_write=True` 先 `require_verified_save_root()`（仅声明路径不够；actual 未验证拒绝），失败不拿锁/不修改任何状态。
  - x55_run：模拟 governor=`performance`、focus=`game`、加入 `slice_members`、登记 `kill_data_name="game:<id>"`（仅 capability 允许时）。
  - external（runemu/existing_service）：不改变 governor/slice/kill；只记 `external=True`。
- 每次 start/finish/exit_request/拒绝/恢复写 `AuditLog` JSONL（`<lock_dir>/events.jsonl`，可 `log_path` 覆盖）；`inspect_lock()` / `recover_stale_session()` 提供只读查看和 dead-payload 安全恢复；`close()` 清理本地 active（测试/退出用）。
- `request_exit`/`finish`：
  - x55_run 的 normal exit request 置 `process_alive=False`（模拟正常退出请求被交付）；`finish(graceful=True)` 退出码0，非 graceful→137；移除 slice/kill，恢复 governor=`ondemand`、focus=`es`。
  - external：`request_exit` 只向 `external_exit_requests` 追加 `(game_id,reason)`；`finish` 仅焦点回 ES，标 `external_manager_cleanup=True`；平台不冒充清理外部进程。
- 不执行任何命令：`launch.py` 不导入 subprocess/os.system；所有状态变化是内存数据，方便测试。

## 7. 测试与不变量

运行：`python run_tests.py`。当前 **150** 个用例（v1.0 的 71 项保留 + v1.1 新增），均在内存/临时目录；含 3 项 C++ parity（需要本地 g++；无编译器时该 class skip）。`python tools/run_cpp_parity.py` 可单独跑 24 个共享向量。

关键不变量（都有断言）：

1. 全杆0.5s：Aether/artemis × 三stage × 20/30/60/120Hz → **300 screen px ±2**；artemis stage 目标按 `1/scale` 换算。
2. 死区0.159不移动；0.16边界移动为0；0.5s 曲线与公式一致；对角速度不超600。
3. 4:3 viewport (160,0,960,720)；四角最终 (160,0)/(1119,719)；黑边坐标不转stage、不产生点击；窗口变1024×768后viewport变(0,0,1024,768)且指针从1119 clamp到1023。
4. 3s隐藏边界：3499ms显示、3500ms隐藏（60Hz）；host/game/native cursor owner单一，不双绘。
5. 20ms双击/两次短点击在20Hz也不丢：每次恰一down/up对，无默认双击；pointer/A/B语义按host。
6. SELECT+START 0.7s→恰一次exit；0.5s→0；START先按/再按SELECT→不泄漏；L1三键→0适配器exit+1 system_emergency。
7. 焦点丢失→释放所有 emit（含pointer+key）、不移动/不注入、回焦非neutral blocked、neutral后恢复；disconnect/suspend同理。
8. 配置：未知schema、重复ID、缺host、未登记adapter、executable/command、重复action/source、reserved source、native指针、host cursor不支持、路径等价duplicate/overlap/case_collision、declared/actual不一致、未知save_root写拒绝、schema v1自动迁移/ v2输出等全部拒绝/通过。
9. 启动：单实例（含多进程竞争/崩溃/孤儿）拒绝、x55_run加入slice/登记kill/finish恢复、runemu/existing_service不重复接管、fallback/no-slice warnings、null或未验证save_root写档前拒绝、JSONL日志。
10. 扩展：只加game JSON；加新native adapter+host不改核心；同游戏切host保持game_id且save_root隔离。
11. v1.1 新增测试模块：`test_save_paths`、`test_migration`、`test_lock`、`test_diagnostics`、`test_robustness`、`test_drafts`、`test_readonly_audit`、`test_cpp_parity`；详见 [TEST_RESULTS.md](TEST_RESULTS.md) 与 [V1_1_ENGINEERING.md](V1_1_ENGINEERING.md)。

**新增行为的流程**：先写一个最小回放/状态测试（失败） → 改 `defaults/host/game` 数据或 `InputCore`/`Viewport` 一份 → 适配器只实现宿主差异 → 跑 `python run_tests.py`。不要为某个游戏复制整段 helper/启动器。

**v1.1 修改公共输入策略的额外流程**：先改 Python reference（`input_core.py`/`viewport.py`）与 `tools/generate_shared_vectors.py` → `python tools/generate_shared_vectors.py` → 同步 `cpp/include/x55/input_policy.hpp` → `python tools/run_cpp_parity.py` + `python run_tests.py`。只改一边不算完成；详见 [POLICY_PARITY.md](POLICY_PARITY.md)。

## 8. 已知缺口与设计取舍

- **START 单独操作在 release 时才发**，为了组合键不泄漏。若实机某游戏必须在 press 时触发 START 菜单，应由 host 配置/适配器使用显式 `start` 绑定并评估是否值得牺牲防泄漏保证（v1 默认要求不泄漏）。本轮未实机调。
- **D-pad 精细速度 0.75×** 是初值，不是平台规范原文固定值；写在 defaults.pointer.dpad_speed_ratio，实机后按手感调。
- **输入事件时间**：离线回放是事件驱动的；真实实现中 artemis-compat 目前 `SDL_GetMouseState` 轮询会丢短点击——迁移时应改为 SDL 事件队列/按下锁存（见 INTEGRATION）。
- **stage 坐标端点**：连续映射到 1022.933/766.933 而非整1023/768 是采用像素中心的数学；实机需用真实 hitbox 验证。本轮 viewport 测试已验证边界。
- **focus 检测**：离线状态机是纯方法调用；真实适配器必须从 Sway `FocusWatch` 或 SDL focus events 接入，不能在失焦后继续调用 core（见架构报告）。
- **不实现**真实 `x55-run`、systemd scope、SIGTERM handler、save flush、音频初始化、GPU/scaler；保留给后续 Windows 设计和 X55 空闲后实机阶段。本轮没有新增常驻服务。
- **未验证**：X55 上实际 ES 命令、真实进程/ cgroup、真实 InputPlumber/SDL 行为、实际休眠。`SystemCapabilities` 是模拟 probe；目前默认值只用于演示决策，不代表实机探测结果。
- **v1.1 仍未验证/边界**：`save_root_actual` 无实机观测；76草案资源候选未回设备核验；锁只覆盖经平台 `LaunchManager` 的启动（旧入口/外部系统服务绕过时不可见）；C++ parity 只覆盖策略状态机，不含 SDL/Wayland 输入/焦点/真实计时；`rocknix_readonly_audit.py` 未在 X55 运行；临时入口未部署。详见 V1_1_ENGINEERING / SAVE_PATH_MODEL / SINGLE_INSTANCE_LOCK / POLICY_PARITY / REAL_DEVICE_PLAN。

## 9. 参考

- 架构调查报告：[ROCKNIX-X55-input-architecture-review.md](../../summer-diagnose/rocknix-input-review-20261220/ROCKNIX-X55-input-architecture-review.md)
- 规范：[platform-plan.md](../../pad-v1/platform-plan.md)
- 测试结果：[TEST_RESULTS.md](TEST_RESULTS.md)
- v1.1：[V1_1_ENGINEERING.md](V1_1_ENGINEERING.md)、[SAVE_PATH_MODEL.md](SAVE_PATH_MODEL.md)、[SINGLE_INSTANCE_LOCK.md](SINGLE_INSTANCE_LOCK.md)、[POLICY_PARITY.md](POLICY_PARITY.md)、[REAL_DEVICE_PLAN.md](REAL_DEVICE_PLAN.md)
