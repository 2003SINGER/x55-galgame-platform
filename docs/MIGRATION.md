# 分阶段迁移方案

目标：从“每个游戏复制一份 launcher + helper + 硬编码键位”迁移到 `x55-platform-v1` 的平台层。**不在本轮执行**；本轮只证明配置/输入策略/适配契约/启动决策可离线运行。现有生产改动必须可单款回退，优先保证存档与游戏正常退出，不追求一次全库切换。

## 0. 迁移原则

- 游戏窗口/GPU 渲染、剧情、原生菜单、存读档、历史、自动/跳过继续由引擎和游戏负责；平台只管输入策略、窗口焦点、生命周期与配置。
- 每次只改变一个层面：先只读核查 → 临时入口 → 一个裸启动游戏 → 两个指针宿主 → 原生手柄负对照 → 分批；不并行改全库。
- 旧 entry、旧 helper、原 profile 全部保留；新配置通过稳定的 `game_id` / `host_id` 选择，切换 host 不改菜单元数据。
- 不改写正式存档：先使用 `save_root=null` + 只读；路径确认后使用隔离副本/测试档；v1.1 起声明 `save_root` 与实测 `save_root_actual` 分开，**仅有声明路径不构成写档许可**；两者 canonical 一致并经隔离副本验证后才允许写档比较（见 [SAVE_PATH_MODEL.md](SAVE_PATH_MODEL.md)）。
- 现存已走 `runemu.sh` 的路线（PortMaster 2）不动；不把 x55-run 硬套到已由系统 scope/独立的服务管理的路线。
- 不新增全局常驻 daemon；统一输入策略以公共库/per-session helper 形式存在。

## 1. 阶段划分

### Phase 0 — 只读核查（暂不写）

- 等第二/三条线释放资源。只读记录：
  - ES 实际 `x55ports` 命令/entry；Aether、artc、YU-RIS、Ren'Py、AliceHub、Majiro、Siglus、mkxp、MZ 的实际 launcher/助手/游戏 PID、`/proc/<pid>/cgroup`、`/tmp/.process-kill-data`；
  - `games.slice` 是否活动（注意 mkxp-z/start.sh 的 Slice=games.slice，与早先报告可能冲突；必须实测）；
  - 当前实际按键/退出/焦点行为，和本原型配置是否一致；
  - 设备文件哈希与本地副本对照。
- 产出 `REAL_DEVICE_AUDIT.md`，明确“已接管/缺失/未知”。未核实字段保持 null/未知，不在配置里假装。

### Phase 1 — 输入参数统一（无需改生命周期）

先做对现有播放器改动最小的一项：Aether 与 artemis-compat 指针统一 **600 screen px/s、0.16 径向死区、1.35 曲线、时间基准、3s 隐藏、失焦 release**。

- Aether：`aether_direct.cpp` 的参数改由公共 config/常量读取；保留内部 pointer 与 host 光标；不失真。先只启用新参数，不改退出/launch。
- artemis-compat：`host_drive.cpp` 的 stage 速度改为 `600/sdl_scale`，鼠标点击改事件驱动/锁存；配置模板由 `hosts/artemis-compat.json` 给出，不再硬编码 `kPadSpeed=520`、`QLOAD=0x39`。
- **验证**：按 TEST_RESULTS 的 replay 断言做实机同输入对照；目标在三种 stage 下可见位移300±10%且 ≥95% 点击捕获。未通过不要进 Phase 2。
- 若有风险，先只对 1 款游戏在临时入口启用新参数，另一条路线保持旧行为作对照。

### Phase 2 — 统一 `x55-run`（生命周期）

先单款试用“临时入口”的 `x55-run`：

- 它识别 `lifecycle`：对 Aether/artc 等裸启动（`x55_run`）加入 `games.slice`、通过标准 `set_kill` 登记引擎主进程名到 `/tmp/.process-kill-data`（只写自己 session 的登记，不覆盖系统共享格式）、保存/恢复 governor/GPU。
- 单实例：已有任何 active game 时**拒绝**第二次启动，不杀旧进程。v1.1 已提供 OS 文件锁 + sidecar + 孤儿检测（[SINGLE_INSTANCE_LOCK.md](SINGLE_INSTANCE_LOCK.md)）；真实 `x55-run` 必须使用它并传真正引擎 payload PID。旧的 `launch-direct.sh`/`artemis-compat-launch.sh` 的“杀旧 PID”只作最后守卫；迁移后先保留但默认不触发。绕过平台直接启动的旧入口不持锁，因此需要入口统一或实机确认。
- 退出：先在 `x55-run` 同时保留 adapter SELECT+START fallback 和系统 L1+SELECT+START 紧急键；确认 `input_sense` 能识别并且游戏优雅退出后，再把 adapter fallback 关掉（`exit_method` 配置或 per-game `normal_chord`）。
- 休眠：验证 `rocknix-games-freeze` 能冻结 x55_run 的 games.slice；恢复后无卡键、剧情不推进；不要求引擎自己实现暂停。
- Ren'Py 现有 systemd 单元要先查实际 slice：若未在 games.slice，后续补 `--slice=games.slice` 还是由现有 service 自己处理需单独试验；`existing_service` 不另起 x55-run。PortMaster/runemu 原样保留。

**退出迁移完成标准**：x55_run 会话 `cgroup` 在 games.slice；`execute_kill`/系统热键能结束它；正常退出优先游戏自身关闭路径；残留进程=0；ES 焦点恢复；governor=进游戏前值；playtime/退出码按 ROCKNIX 0/137/143 语义处理。

### Phase 3 — 公共 Python 输入库 + 对手柄/系统指针路线

- 把 YU-RIS、AliceHub、Majiro、Siglus 的重复 `find_gamepad`/`FocusWatch`/`speed`/uinput `Pointer`/`VirtualKeyboard` 声明合并为一份 `x55_input_core`（Python，stdlib+Linux modules）；profile 从 `config` 的 host/game 派生。
- 速度从固定 `11 px/16ms` 改为 `600 screen px/s * dt`（按配置）；沿用它们的 Sway focus 订阅；补/保留失焦释放。
- 保留各宿主原有的输入方式（uinput 指针/键盘、SDL GameController），不强行改成系统指针；`system_pointer` 以后只作为备选。
- mkxp-z 继续键盘映射但补 FocusWatch + games.slice；MZ 继续 Chromium Gamepad API + x55-run 退出；Ren'Py 保持原生手柄，统一退出方式。
- 未确认的宿主按键/菜单键继续 `null` 或 `unbound`，不得猜。

### Phase 4 — 统一规范/体验收尾

- 光标视觉统一（宿主自绘12×12或系统主题同尺寸；禁止双光标）；3s 隐藏一致；
- 音频：移除 Majiro `dummy`（若做音视频支持则另立项；否则显式标“无音”而不是假装正常）；统一 `PULSE_SERVER`/`SDL_AUDIODRIVER` 由启动环境给出；游戏不修改系统 sink 音量；
- 错误/退出/休眠/失焦回归矩阵覆盖；UX 参数（速度/死区/曲线/DPad 比率）由配置文件调整，无需改代码；
- 发布 `x55-platform-v1` 文档与配置 schema；新引擎按 `INTEGRATION.md` 接入；旧脚本列为 deprecated 但保留回退一个周期。

## 2. 路由迁移顺序建议

1. **Aether 樱之刻 + 独立 Artemis 樱之刻**：作为指针手感对照首批；两者都有较成熟输入/退出与日志，容易校准。仅临时入口。
2. **Aether 其他 34 + artc 其他 1**：等首批稳定后生成配置，按游戏分批；保存键未确认的仍保持 `save/load=0`/不映射。
3. **Ren'Py**（原生手柄负对照）：先只验证统一退出/生命周期/slice，不动其原生映射与菜单。
4. **YU-RIS 16**：集中合并公共 Python 库；先一款 Windows/设备只读；确认 `yu-cli` 焦点/休眠/退出状态。
5. **AliceHub/Majiro/Siglus/mkxp-z/RPG Maker MZ**: 按共享库/原生路线逐一迁移；Majiro 音视频是独立工作，不在平台层“假装修”。 
6. **PortMaster 2**：保持 runemu，只确认菜单/退出/休眠已有能力，不用平台重写。
7. **旧 yuris-tyn 特殊入口**：先确认是否仍启用，再决定迁移或归档；不要直接删。

## 3. 配置迁移映射

- Host 配置由**实际启动链**决定，不从菜单合集猜：当前 Aether 35、artc 2、YU-RIS 16、Ren'Py 12、AliceHub 4、Majiro 1、Siglus 1、mkxp-z 2、MZ 1、PortMaster 2（另有扫描工具1）。
- 旧 `gamepad-profiles/*.conf` 的 save/load/history 值只能作为候选；每种游戏按键必须按原生 `advkey.def`/实际 UI 核对后才写进 host/game bindings。已确认的示例：Sakura 系列 `QSAVE=0x73/F4`、`QLOAD=0x74/F5`、`SAVE=0x75/F6`、`LOAD=0x76/F7`、`BACKLOG=0x77/F8`；其中 artc 现硬编码 QLOAD=0x39 对这两作是错的。Aether 对应 profile 目前 save/load 仍为0（未实装）。
- Aether 内部 pointer 的 `600 screen px/s` 与 artc stage `520 px/s` 的差异，迁移后由公共 `pointer` 配置单一来源产生：host 配 `display.stage_size`；adapter 按 viewport 反算 stage 速度；不再在各 host 文件里写 520/600。
- 同一 game 的多个 host：配置里 `hosts` 列表带不同且不重叠的 `save_root`；`default_host` 是玩家默认打开；换 host 不改 `game_id`、名称、封面、分类（这些在 ES gamelist，与平台配置解耦）。
- **save_root 的真实值**未核实前保持 `null`；首次实机确认后填声明根目录与观测到的 `save_root_actual`，确认 canonical 一致并建隔离副本，不直接对正式目录做写回测试。v2 配置 + v1→v2 迁移见 SAVE_PATH_MODEL。

## 4. 验收门（每阶段)

- 离线测试 `python run_tests.py` 全绿；新增行为加测试，不改旧断言以掩盖。
- 实机每阶段先只读；临时入口试验通过后才改生产入口；每款保留原 entry 备份。
- 输入：0.5s 满杆达标速度、四角/黑边命中、短按一次、失焦/回焦无卡键、无单键泄漏、L1三键由系统接管。
- 生命周期：单实例拒绝、正常退出和紧急退出均干净、governor/焦点/音频恢复、games.slice 生效、休眠冻结/恢复无卡键。
- 存档：隔离不混；`null` 不写；需要写档的实验使用备份/临时副本；任何切 host 前确认不共享 root。
- 回滚：每款、每阶段可回退（见 ROLLBACK.md）。

## 5. 不迁移/暂缓

- 不重做游戏原生菜单/自动/历史/存读档；不新增长驻守护进程；不做全屏统一渲染器/整帧读取；不统一所有引擎的 GPU 渲染。
- 不把 PortMaster 已有 runemu/gptokeyb 流程重写；不把 Ren'Py 原生手柄降级为虚拟鼠标。
- 不迁移旧 yuris-tyn 特殊菜单逻辑（如果仍有入口启用，先清单化后再决定）。
