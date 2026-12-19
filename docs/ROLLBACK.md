# 回滚方案

## 当前轮（仅离线原型）

本轮**没有部署到 X55、没有调用真实启动命令、没有修改 `pad-v1`/其他开发线/正式配置**。

- 回滚整个原型：删除/重命名本仓库目录（不推荐删除；移走即可），或只回退 `git`/文件副本；不影响任何生产入口。
- 运行产物只位于 `x55-platform-v1/tests/results/`（测试输出/回放矩阵）；测试全部使用临时目录与内存，不写用户配置/设备目录。
- 重新确认边界：`python run_tests.py`、`python -m x55platform validate`；没有外部副作用。

## 将来实机接入时的回滚层次

设计目标：**每款游戏、每个阶段都可单独回退**，不以同名全局杀进程作常规退出。

### Level 0：只读/核查

没有写设备，无需回滚；只保存审计日志哈希。

### Level 1：临时入口实验（推荐首个实机改动）

- 新增一个独立临时 entry（如 `entries/_x55exp-*.sh`）调用临时 `x55-run`；不覆盖原 entry、不改默认 `es_systems.cfg` 命令、不改正式 profile。
- 观察/验收后停用临时 entry 即可；若脚本错误，原 entry 仍在。
- 不把测试存档写入正式 `save_root`（或先把正式存档备份；`save_root=null` 或 `save_root_actual=null` 均拒绝写档；v1.1 见 SAVE_PATH_MODEL）。
- 重启 ES/设备前后确认无残留 `x55-run`、游戏和 helper；governor 恢复 ondemand，音量/焦点恢复。

### Level 2：单款游戏切入平台

- 保留原 entry 一份（`*.bak-before-x55platform-YYYYMMDD` 或临时目录），平台配置只把该 `game_id` 的 `default_host` 切到新 host/新参数；回退时把 entry/ default_host 改回旧路径。
- 旧 launcher/helper 不删除，留一个回退周期。
- 新配置的 `save_root` 必须与原正式存档不同，或先经过核实的只读/备份验证；回退时原存档未被污染。
- 若平台配置/校验失败：恢复旧 `default_host` 与 entry 即回到旧行为；不要删除原 profile/存档。
- 如果平台新增环境变量/路径：保留关闭开关（例如 `X55_PLATFORM=0` 的旧路径分支计划，在真实实现时加），本原型未实现这些开关，只定义策略。

### Level 3：生命周期 `x55-run` 或统一输入库出问题

| 问题 | 回退动作 |
|---|---|
| `x55-run` 不启动/不聚焦/不恢复 | 将 entry 改回旧 launcher；必要时 `systemctl stop` 自己会话产生的 transient scope；核对 `slice_members`/`kill_data` 只清自己的登记，不碰全局 |
| 游戏无法正常退出（正常 chord 无效） | 先保留 adapter SELECT+START fallback（在 Phase2 验证前就是默认）；系统 L1+... 作为人工退出后检查残留；不改为杀全系统同名进程 |
| 休眠/恢复卡键 | 先从 games.slice 切回旧启动路径；核对 fake-suspend 是否在运行；必要时人工按电源键恢复；不直接删系统配置 |
| 输入速度/坐标不对 | 仅改该 host/game 的 `pointer` override；不改公共 `defaults` 直到其他路线稳定；回退该 override |
| 存档路径错误/混档 | 立刻停止写；`save_root`/`save_root_actual` 改回 null；使用备份/副本核验；不删除正式存档；切换 host 默认前恢复原设置 |
| 单实例锁/孤儿状态异常 | 只读 `inspect_lock`/日志判断 active/stale/payload；不手删活锁、不杀无关进程；owner 已死且 payload 已退出才 `recover_stale_session`；必要时按 REAL_DEVICE_PLAN 回退临时入口。 |
| 新增引擎/宿主失效 | 移除/禁用其 host 与 game.hosts 引用，恢复 `default_host` 到旧宿主；公共核心与其它 host 不受影响；adapter 仅注册时新增，回滚可移除登记/配置 |
| 原生手柄路线行为变差 | 其 `input_mode=native` 不进入虚拟鼠标路径；回退其映射覆盖到旧映射；保留原 Ren'Py `zz`/SDL 映射 |

### Level 4：配置/版本级回滚

- 配置全部带 `schema_version`（当前2；v1读取时内存迁移，`migrate-config` 落新副本）；未来版本升级应同时保留旧版 schema 读取器或兼容转换，未知版本拒绝而非猜测。回退时用旧配置目录替换新目录即可（建议 `config/` 整体备份）；不要直接覆盖生产配置。
- `ResolvedConfig` 是纯函数解析 + 校验；可用 `python -m x55platform validate` 在切换前预检；失败就不切。
- 设备文件哈希清单（按开发线）保留；任何平台文件撤下前确认只撤自己的文件。

### 回退后必须检查

1. 无残留游戏/助手/`x55-run`/临时 scope 进程；ES 在屏并有焦点。
2. CPU/GPU governor 回进入前值（通常 ondemand），风扇/性能设置回原值；音量未被测试脚本改动。
3. `games.slice` 不再有本次 scope；`/tmp/.process-kill-data` 不含本会话残留（注意不要清系统其他会话的记录）；平台 state 目录的 `active-session.lock/json` 显示无活锁/无 orphan（仅只读 inspect；不在活锁期间删文件）。
4. 正式存档目录内容/哈希与实验前一致；隔离存档不写到正式路径。
5. 重新跑旧 entry 的 smoke（标题/正文/退出/声音）；记录回滚原因/时间到 HANDOFF 和对应报告。

## 严禁的回滚/清理方式

- 不用 `killall -9` 同名进程（可能杀第二个助手/其他引擎）；优先退出/停自己的 scope/session。
- 不删除、覆盖或“重建”正式存档；先备份和只读核对。
- 不恢复/覆盖系统 `system.cfg`、`input_sense`、Sway 全局配置；平台层只改自己的配置/entry。
- 不把离线原型的逻辑 `save_root` 当作真实路径直接写设备；不把平台默认参数变化当成“已校准”。
