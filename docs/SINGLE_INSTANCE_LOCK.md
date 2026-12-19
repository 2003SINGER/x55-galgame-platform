# 跨进程单实例锁（v1.1）

## 1. 问题

v1.0 的 `LaunchManager.active` 只在 Python 进程内有效。两个独立启动器同时启动，各自看到空的内存记录，就可能同时启动两个游戏，覆盖存档/抢焦点/破坏性能状态。

v1.1 增加 OS 级 advisory file lock + owner metadata；`LaunchManager.start()` 在修改任何内存/模拟系统状态前先拿锁。**不杀旧进程**：拿不到锁就明确拒绝并报告 holder。

## 2. 文件布局

默认 `state_dir = <project>/.state`，可用构造参数 `LaunchManager(..., lock_dir=...)` 或环境变量 `X55_PLATFORM_STATE_DIR` 覆盖。实机应放 `/run` 或 `/storage/x55-port-tests/platform-test/state`（待实机方案）。

```
<lock_dir>/
  active-session.lock      # OS 锁文件（首字节加锁；文件大小≥1）
  active-session.json      # 原子写入的 owner sidecar（metadata）
  events.jsonl             # AuditLog 追加日志（可单独 log_path 覆盖）
```

- **OS 锁**：Windows `msvcrt.locking(fd, LK_NBLCK, 1)`，POSIX `fcntl.flock(fd, LOCK_EX|LOCK_NB)`。
- **sidecar**：Windows 锁定字节区域会阻止其他句柄读取该字节，所以 metadata 不放锁文件内，而放相邻 JSON：先写临时文件 `fsync`，再 `os.replace` 原子替换；reader 对短暂空/半文件重试。
- **自动释放**：锁绑定 open fd；owner 进程崩溃/被杀时 OS 释放，无需清理僵尸锁。sidecar 保留用于识别 stale/orphan。
- 正常 `release()`：仅当 sidecar token 与自身匹配才删除（防误删后续 owner 的 metadata），然后解锁/关 fd。

## 3. 状态与判定

`CrossProcessLock.acquire(game_id, host_id, owner, payload_pid=None)`：

1. 打开/创建 lock file，非阻塞加锁。
2. 失败 → 读取 sidecar（带短暂重试，覆盖 winner 刚拿锁尚未写 sidecar 的窗口）→ `LockBusyError(message, holder)`。
3. 成功 → 读 sidecar 旧记录：
   - 若旧 `payload_pid` 存活且 != 当前进程 → `OrphanSessionError`（上一 owner 已死，但它记录的游戏进程仍在跑）；释放刚获得的 OS 锁，不写新 metadata；**不启动第二个游戏**。
   - 否则旧记录为 stale（dead payload 或未记录）→ 允许覆盖；`LockRecord.stale_cleared` 保存旧 metadata 供日志/审计。
4. 写新 metadata：`token`（uuid4）、`pid`（holder）、`payload_pid`（实际游戏/会话 PID；离线默认=当前进程，可传子进程 pid 模拟）、`game_id`、`host_id`、`owner`、`acquired_at`、`state=active`。

`payload_pid` 为什么重要：如果只记 holder PID，owner 崩溃后 OS 锁释放、但游戏子进程可能 orphan 存活；下一次启动只凭锁空闲会误判安全。记录 payload 并在 stale 时做存活检查，才能“安全恢复”。

`inspect()`（只读，不抢锁）返回：

```python
LockInspection(path, active, metadata, holder_alive, payload_alive, stale)
```

- `active=True`：有活进程持 OS 锁；metadata 可能为空（极短窗口）。
- `active=False, stale=True`：OS 锁空闲但有旧 sidecar（异常退出遗留）；`payload_alive` 决定可立即覆盖还是必须先处理 orphan。
- `inspect` 会短暂尝试非阻塞锁并立即释放，不改变持有人。

`recover_stale(force=False)`：

- 若 OS 锁被活进程持有 → `LockBusyError`（永不抢活锁）；
- 无 stale metadata → `{"recovered": False, "reason": "no_stale_metadata"}`；
- payload 仍活且 `force=False` → `{"recovered": False, "reason": "payload_still_alive", "holder": ...}`；
- payload 已死/无 payload，或显式 `force=True` → 清 sidecar，返回 `{"recovered": True, "cleared": previous}`。

`LaunchManager.recover_stale_session(force=False)` 封装之（仅当 manager 无 active 时）；`force` 不用于自动启动。

## 4. LaunchManager 集成

`start(game_id, host_id=None, *, save_write=False, payload_pid=None)` 顺序：

1. resolve/active（内存，快速路径）
2. `save_write` 的 `require_verified_save_root()` 检查（不通过 → 无锁无状态变化）
3. `plan()`（lifecycle/能力检查，无锁）
4. `CrossProcessLock.acquire(...)`（可能在 `save_write`、plan 失败后不必要地未拿锁）
5. 创建 `SimulatedSession`（带 `lock_token`/`payload_pid`/`lock_path`），改 governor/focus/slice/kill（x55_run 时），写 history+audit
6. 任一异常 → 回滚 active/释放锁，然后抛出。

`request_exit` 记录审计；`finish`/`stop` 做原状态恢复，然后释放锁并清理 sidecar；`close()` 对所有 active 调非 graceful finish（测试/清理用）。

生命周期与锁的关系：

- **x55_run**：一个游戏进程/会话；真实实现里 payload_pid 应为启动出的引擎 PID（不是 wrapper 自己的 PID）。
- **runemu/existing_service**：经平台 start 时也拿锁、写 owner metadata；平台不重复启动或登记 kill。但**如果它们绕过平台、直接由旧系统入口启动**，锁文件不存在/不被持有，平台无法感知——这是已明确边界；v1.2 入口统一后才会覆盖这些路径。
- 单实例是**全局一个 active game**（不同 game 同样拒绝）；这是安全优先于并发的选择，符合“第二启动先拒绝”。

## 5. 日志

`AuditLog` 默认 `<lock_dir>/events.jsonl`，追加 JSONL，每行 `ts/event/pid/...`：

- `start`: game/host/owner/lifecycle/lock_token/payload_pid/stale_cleared
- `start_rejected`: reason=`already_active_in_manager|lock_busy|orphan_payload_alive`, holder
- `exit_request`: game/reason/owner/use_x55_run
- `finish`: graceful/exit_code/governor/focus/owner
- `recover_stale`: recovered/reason/cleared

失败/异常不覆盖历史；多个 manager 追加同一日志。日志是离线模拟日志，不包含真实系统命令输出。

## 6. 多进程测试证据（`tests/test_lock.py` 10项）

测试使用真实子进程（`tests/_lock_worker.py`）和临时目录：

1. 正常拿/放锁，metadata 清除。
2. 同进程两个 `CrossProcessLock` 互斥；holder metadata 完整。
3. 人工写入 dead-pid stale metadata → `inspect.stale`、`payload_alive=False`、acquire 记录 `stale_cleared`。
4. 父进程持锁时子进程 `try` → 返回 `AlreadyRunning`，holder game/token/PID 与父一致；父 finish 后子进程成功。
5. 子进程 `hold 0.8s` 活锁：父拒绝，子正常退出后父成功。
6. **6 个独立子进程同一 barrier 竞争**：exactly 1 winner，5 losers 均 `AlreadyRunning`，holder PID 指向 winner。
7. 子进程 `crash`（`os._exit(9)` 未 release）：OS 锁自动释放，inspect stale；下一次 start 成功并记录 `stale_cleared`、审计日志。
8. 子进程 `orphan`：owner 崩溃 + payload 子进程存活；父 start 抛 `OrphanSessionError`，`recover_stale` 返回 `payload_still_alive`；杀掉 orphan 后 `recover_stale` 成功，start 成功。
9. 活锁存在时 `recover_stale` 抛 `LockBusyError`，子进程 recover 也报 LockBusyError；不抢锁。
10. dead stale metadata 可被 `recover_stale` 正常清除。

（`test_robustness` 中另有 manager close/crash-restart 测试。）

## 7. 边界与未验证

- 锁是**本地文件系统 advisory lock**；不要放在 NFS/CIFS 等不可靠锁语义的路径。X55 的 `/run`/`/storage` 本地文件系统待实机确认。
- 锁只能保护遵守协议、经 `LaunchManager` 启动的进程；旧脚本或系统外部启动不持锁（见上）；系统级“一个游戏”最终仍需 ES/入口统一调用平台。
- 没有真正实现 `x55-run`、payload 监控/父子进程管理；`payload_pid` 目前是离线传入/当前进程模拟。真实 wrapper 要传引擎 PID、建立 process group 或子会话，并保证 `finish` 等待/清理逻辑。
- 没有真实断电/文件系统崩溃测试；基于 OS 锁自动释放与 sidecar 原子替换的设计推理 + 子进程 kill 测试。
- Windows 与 POSIX 两套系统调用路径：Windows 已本地实测；POSIX 分支按 `fcntl.flock` 设计，未在 WSL/设备上运行（本轮禁止 WSL）。
- PID 重用极端情况：stale `payload_pid` 恰好被无关进程重用会被误判为存活（保守拒绝启动，不会误杀/误启动）；可用 token/启动时间/cgroup 进一步消歧，列为实机增强。
