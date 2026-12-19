# 公共输入策略：Python / C++ 同源实现与共享测试向量（v1.1）

## 1. 目标

v1.0 只有 Python 参考实现。真实宿主中 Aether 和 artemis-compat 是 C++，Ren'Py/Python helper、YU-RIS/AliceHub 等是 Python。若各自按文档重写，速度曲线、死区、失焦、退出 chord 会逐渐分叉。v1.1 提供：

1. **一个权威参考**：`x55platform/input_core.py` + `viewport.py`（Python，本仓库测试最多）。
2. **一个 C++17 对应实现**：`cpp/include/x55/input_policy.hpp`（header-only，无 JSON/OS 依赖，真实 C++ host 可直接编译进去）。
3. **同一组共用配置字段**：从 `ResolvedConfig` 取 `pointer.*`、`cursor.hide_after_ms`、`exit.*`、`input.dpad_mode`、`bindings` 等填入 C++ `Config`/`Viewport`（或构建期生成常量头）。
4. **同一组共享测试向量**：`spec/shared_vectors.json` + `.tsv`（24 cases），Python 与 C++ 读取同一份事件脚本/期望摘要；两者都必须过。
5. **防分叉流程**（见 §5）。

> C++ 头实现的是 `InputCore` 的策略状态机（指针/viewport/click/键/native/START guard/退出 chord/焦点/断开/挂起/光标隐藏），**不包含**真实 SDL/uinput/窗口事件采集、进程启动、系统热键、光标绘制。那是 host adapter/launcher 的职责；策略函数由本头统一提供。

## 2. 目录

```text
spec/
  shared_vectors.json     # 24 cases: events + expected summary + tolerance
  shared_vectors.tsv      # same cases as flat scripts for C++ runner
cpp/
  include/x55/input_policy.hpp
  tests/shared_vector_runner.cpp
tools/
  generate_shared_vectors.py   # Python reference -> spec JSON + TSV
  run_cpp_parity.py            # compile runner with local g++ -> compare to JSON
tests/test_cpp_parity.py       # runs Python reference check + C++ parity (skip C++ if no compiler)
```

## 3. C++ 接入方式

### 3.1 配置字段映射

| `ResolvedConfig` / JSON | C++ `Config` |
|---|---|
| `input_mode == internal_pointer/system_pointer/native` | `Config::mode` |
| `input.dpad_mode == pointer` | `Config::dpad_pointer` |
| `pointer.deadzone` | `Config::deadzone` |
| `pointer.curve_exponent` | `Config::curve_exponent` |
| `pointer.max_speed_px_s` | `Config::max_speed_px_s` |
| `pointer.dpad_speed_ratio` | `Config::dpad_speed_ratio` |
| `cursor.hide_after_ms` | `Config::cursor_hide_ms` |
| `exit.hold_ms` | `Config::exit_hold_ms` |
| `exit.normal_chord` | `Config::exit_normal_enabled` |
| `exit.chord`, `exit.emergency_chord` | `Config::exit_chord/emergency_chord`（默认 select/start、l1/select/start） |
| `bindings[].source -> emit` | `Config::bindings`（emit 同词汇 `pointer_left|pointer_right|key:0x..|native:...`） |
| `display.stage_size` + platform output 1280×720 + contain | `Viewport::fit_stage(stage_w,stage_h,1280,720)` |

- JSON 解析**不放进 C++ 策略头**：真实 host 可在启动时由平台把 resolved 值写入一个小的生成头/环境/CLI 参数；或 host 已有轻量 JSON 解析（Aether/artc 可复用平台生成值）。关键是策略数值不在 host 代码里再写一套。
- 主机在收到事件时调用 `InputCore` 方法：轴→`set_axes`，按钮→`button_down/up`，焦点/断开/挂起→`set_focus/set_connected/set_suspended`；渲染循环每帧调 `advance(dt_ms)`。Host 只需实现 `EventSink`：
  - `on_pointer_move(x,y)`：Aether 内部 screen 指针；artemis 用 `viewport.screen_to_stage(x,y)` 转 stage 后发 Lua/鼠标；system-pointer/uinput 模式发相对屏幕位移（需先按实机校准）。
  - `on_pointer_button(button,down,x,y)`：Aether/artc 的 down/up（非双击）；`button=0` 左、`1` 右。
  - `on_key(code,down)`：原生键码（X/Y/space/history/back 等由 host config bindings 决定）。
  - `on_native(action,down)`：原生手柄逻辑事件（native 宿主用，**不得**触发指针）。
  - `on_exit_request("normal_chord")`：交给 launcher/正常退出路径（真实 `x55-run` 或宿主 native quit）。
  - `on_system_emergency(buttons)`：应用**不注入**；由 ROCKNIX 系统热键拥有。
- C++ `InputCore` 不负责画光标；`cursor_visible()` 返回策略状态，host 只在 config `cursor.owner=host` 时按该状态绘制（Aether 12×12），owner=game/system 时不画（禁止双光标）。viewport clamp 已由核心做；adapter 转 stage 时可再次 guard。

### 3.2 Aether / artemis-compat 迁移建议

- **Aether**（Sway/内部 1280×720 screen 指针）：把当前 `aether_direct.cpp` 手写指针/退出/焦点逻辑替换为 `x55::policy::InputCore`；`EventSink` 直接把 `on_pointer_move` 写内部 cursor、`on_pointer_button` 发 `ENGINE_INPUT_EVENT_POINTER_*`、`on_key` 发 `send_key`。host 自绘光标按 `core.cursor_visible()` 与 `cursor.hide_after_ms`（3s）控制；不再写死600/3s/退出 chord。
- **artemis-compat**：C++ 中调用同一头；`Viewport` 用游戏 stage size 和实际 SDL 输出尺寸构造；`on_pointer_move` 转 stage，`on_pointer_button` 调现有 `ClickAt`；**鼠标 down/up 必须事件驱动或按下锁存**，不能每帧只查 `SDL_GetMouseState`（否则短点击会丢）；退出 chord 交给 host callback，接入 x55-run 后再关 fallback。
- **Python helper**：继续用 `x55platform.input_core.InputCore` 或将其纯逻辑部分以同版本引入设备 Python 路径；事件映射到现有 uinput/uinput键盘/SDL GameController；不复制速度公式。Python 侧已有 `tests/test_cpp_parity.py::SharedVectorTests` 校验向量，C++ 侧有 `CppParityTests`。
- **native 宿主**（Ren'Py/Chromium MZ 等）：`mode=Native`，只调用 native/key/chord 逻辑，不构造指针或调用 `on_pointer_move`；共享向量中的 `native_tap_60`、`native_exit_chord_60` 覆盖。

## 4. 共享向量说明

- 文件 schema：`spec/shared_vectors.json` → `{vector_schema_version, policy_version, cases:[{name, host_id, stage_size, hz, duration_ms, events, expected, tolerance}]}`。
- `events` 与 `Timeline` 事件语法相同（`axis/button/focus/connected/suspended/window/stage_size`），由 Python `replay()` 消费；C++ runner 读 TSV，执行同样事件/帧时钟语义（同时间点先积分旧输入再应用事件；ticks=floor(duration/dt + 1e-9)；键按 1e-9 秒分组）。
- 摘要字段（18个）：`distance_screen`, `final_screen_x/y`, `cursor_visible`, `blocked`, `exit_requests`, `exit_request_count`, `system_emergency`, `pointer_moves`, `pointer_down_0/up_0/down_1/up_1`, `key_down/up`, `native_down/up`, `native_events`。
- 24 个 cases：
  - `full_right_{20,30,60,120}`：Aether 0.5s full → screen+300 exactly；所有帧率；
  - `artemis_1024_full_right_60`（stage+320）、`artemis_ultrawide_full_right_60`（stage scale 0.5 → +600 stage）；
  - `diagonal_200ms_60`（120 screen）、`below_deadzone_60`（0）、`half_stick_1000_60`（1.35 曲线期望）；
  - `cursor_visible_3499_60` / `cursor_hidden_3500_60`；
  - `short_click_20hz_aether`（20ms click @20Hz 仍一对）、`short_click_and_back_60hz_artemis`、`native_tap_60`、`start_alone_aether_60`；
  - `exit_chord_60`, `exit_chord_20hz`, `exit_triple_l1_60`, `start_then_select_60`, `native_exit_chord_60`；
  - `focus_loss_neutral_gate_60`, `disconnect_neutral_gate_60`；
  - `artemis_dpad_pointer_60`（225 screen）、`artemis_window_resize_60`（clamp + viewport change）。
- 期望值来自 Python `replay()` + adapter 事件汇总，容差：浮点位置/距离 0.05px，其他计数精确。生成器 `tools/generate_shared_vectors.py` 重新生成；不要手改 `.tsv`。

## 5. 修改流程（防分叉）

1. 先改 `x55platform/input_core.py` / `viewport.py` 或配置语义（v1.1 的权威参考）。
2. 改 `tools/generate_shared_vectors.py` 的 case 定义（或新增），运行 `python tools/generate_shared_vectors.py` 重新生成 `spec/*`。
3. 同步改 `cpp/include/x55/input_policy.hpp` 到相同行为。
4. 运行：
   ```powershell
   python tools/run_cpp_parity.py
   python run_tests.py
   ```
   `tools/run_cpp_parity.py` 用本地 g++（`g++ -std=c++17 -O2 -static-libgcc -static-libstdc++`）编译 `cpp/tests/shared_vector_runner.cpp`，加载同一 `spec/shared_vectors.tsv`，与 `spec/shared_vectors.json` expected 逐字段比较；`tests/test_cpp_parity.py` 里也跑一遍（无 g++ 时只跳 C++ 类）。
5. 两个实现都过才可进实机；只改一边/只改文档不算完成。不要为了“通过”放宽 tolerances 或删 case；新增行为要加 case 和 Python 解释器测试。

本地已验证：MinGW g++ 16.1.0 + Python 3.14.3，24 cases / 0 mismatches（详见 [TEST_RESULTS.md](TEST_RESULTS.md)）。

## 6. 没包含 / 风险

- C++ header 不含 timer/clock 源、真实按键/轴读取、焦点事件订阅、宿主退出/信号处理；host 必须正确驱动 `advance` 的时间和 focus/disconnect/suspend（不能失焦后继续调用/继续发）。
- C++ `Config` 的 `cursor_host` / owner 不在核心状态机内（只影响 host 是否画）；`cursor_visible()` 语义与 Python 相同 3s。viewer 的真实绘制/双光标需实机验证。
- Windows 上没有真实 SDL/Wayland；C++ 的 SDL 接入、Wayland坐标、系统加速/缩放只能 X55 实机验证（v1.3 计划）。
- 目前 `system_pointer` 模式在 C++ 头中按 screen 指针路径处理（与 Python 的 system-pointer 类似）；实机需按 v1.3 校准系统加速度/相对位移，不以离线数学结果替代。
- Python `InputCore` 的 `start` guard（release 时补发）是 v1 设计选择；C++ 一致实现；若实机某游戏必须 press 时触发 START，需要重新设计并同步向量/两实现，不能单边改。
