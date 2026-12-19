# 保存路径模型（v1.1 / schema v2）

## 1. 为什么改

v1.0 用 `save_root` 原始字符串做重复检查。实际 `saves/aikagi-2/artemis-compat`、`saves/aikagi-2/artemis-compat/`、`saves/aikagi-2/artemis-compat/.`、`saves/aikagi-2/x/../artemis-compat` 指向同一目录，却会被当成不同 root；父目录与子目录（如 `saves/x` 与 `saves/x/aether`）也可能重叠。更根本的是：**配置里声明的路径，不一定等于引擎真正写入的位置**（《樱之刻》已有实证）。

v1.1 把这两个概念拆开，并把比较建立在规范化/真实路径身份上。

## 2. 字段语义

游戏 `hosts.<host_id>`：

| 字段 | 类型 | 含义 | 写档许可 |
|---|---|---|---|
| `save_root` | string 或 null | **声明**保存根（逻辑位置，供配置/菜单/审计引用） | 否，单独不够 |
| `save_root_actual` | string 或 null | **实际观测**的引擎写入位置；null=尚未核实 | 非 null 且与声明一致才是 |
| `overrides` | object | 游戏级参数覆盖（不包含上述路径字段） | — |

- `ResolvedConfig.save_root_declared`（`save_root` 为兼容别名）：声明值。
- `ResolvedConfig.save_root_actual`：实际观测值。
- `ResolvedConfig.save_root_verified = save_root_actual is not None`。
- `require_save_root()`：只检查声明是否存在（旧调用语义，**不是写档许可**）。
- `require_verified_save_root()`：写档实验的硬门禁；`save_root_actual` 为 null 直接 `ConfigError`。
- `LaunchManager.start(..., save_write=True)` 和 `preflight(..., save_write=True)` 使用 verified 门禁；`save_root` 有值但 `save_root_actual=null` 也会被拒绝（`E_SAVE_NOT_VERIFIED` / `ConfigError`）。
- `save_root_actual` 有值但 `save_root=null` 时 `verified=true` 但给 warning `W_SAVE_DECLARED_MISSING`（建议同时声明）。

**当前所有 bundled config 的 `save_root_actual` 都是 null**：6 个非空 `save_root` 只是离线逻辑示例；`validate` 报告 `verified_save_roots=0`, `unverified_save_roots=6`。任何正式写档前必须实机观察并填入 actual。

## 3. 规范化与身份

`x55platform/paths.py`：

1. **词法规范化** `normalize_logical_path`：
   - 接受 `\` 作为分隔符（Windows 手写配置），统一为正斜杠；
   - 折叠重复斜杠；`posixpath.normpath` 处理 `.`、`..`；去掉尾斜杠；
   - 保留内部/前导空格（POSIX 文件名合法）；空/纯空白拒绝；
   - 相对路径与绝对路径保持各自命名空间；绝对路径保留前导 `/`。
2. **canonical identity** `PathResolver.identity(raw)`：
   - 词法路径；
   - 可选 `virtual_symlinks` 别名映射（最长前缀、支持链、防循环），用于离线测试/审计快照；先匹配逻辑相对路径，再匹配 base-joined 路径；
   - 可选 `base_dir`：相对路径拼成绝对路径；如果目标实际存在（或 symlink/junction 指向），使用 `os.path.realpath`；
   - 最终 `canonical = real or absolute or lexical`。
3. **冲突比较** `identities_conflict(a,b)`：
   - canonical 相等 → `duplicate`；
   - canonical 仅大小写不同 → `case_collision`（目标 ext4 区分大小写，但为避免 Windows/跨文件系统歧义也拒绝；比较同时检查 casefold）；
   - 一方为另一方父目录（或大小写折叠后父子） → `overlap`；
   - 否则不冲突。
4. **声明 vs 实际** `validate_declared_vs_actual(declared, actual)`：
   - canonical 相等 → 一致；
   - 仅大小写不同 → `case_collision`；
   - 一方父目录 → `overlap`；
   - 否则 `mismatch`；均导致 `ConfigError("save path declared vs actual inconsistent (...)"...)`。

注意：`save_root` 相对路径在 offline 无 `base_dir` 时 canonical 即规范化相对路径；在实机应传入 `base_dir`（例如 `/storage/x55-port-tests` 或真实存储根）解析实际存在路径。`ConfigStore(root, path_resolver=PathResolver(base_dir=...))` 是入口；实机探针会传入。

## 4. 全局冲突规则（跨所有 game/host）

在加载并校验所有配置后，`ConfigStore._validate_save_paths()` 执行：

- 对每个 `(game_id, host_id)`，把 declared/actual 分别转 canonical；若两者都存在且不一致 → 抛错。
- 对审计行之间的声明的和实际的所有 canonical 身份做两两比较：
  - 不同宿主/游戏的任何 declared/actual 身份若 duplicate / case_collision / overlap → 抛错，错误包含两者 game/host、raw、canonical、冲突类型。
  - 同一条目的 declared vs actual 已单独检查；同一身份重复出现是允许的（verified 后 actual 与 declared 相等）。
- `save_root=null` 条目跳过冲突比较（未知，不能假称安全）；写档仍拒绝。
- 结果 `ConfigStore.path_audit()` 返回每行：`declared`, `declared_canonical`, `actual`, `actual_canonical`, `verified`, `status`（`verified` / `verified_actual_only` / `declared_only_unverified` / `unknown`）。
- `validate_store` 汇总：`save_roots`（非空条目数）、`verified_save_roots`、`unverified_save_roots`。

**注意**：拒绝父/子重叠是比 v1 更严格的安全选择。若未来某个游戏确实需要一个公共父目录 + 子目录，不受支持；应当给每个 host 独立的根或明确新增例外类型（当前不提供，避免绕开隔离）。同游戏多 host 的 root 必须 sibling/分离。

## 5. 错误信息示例

```
duplicate save_root: aikagi-2/aether (declared='saves/aikagi-2/artemis-compat/' -> 'saves/aikagi-2/artemis-compat') conflicts with aikagi-2/artemis-compat (declared='saves/aikagi-2/artemis-compat' -> 'saves/aikagi-2/artemis-compat'); different engines/games must use disjoint save roots
overlap save_root: ...
case_collision save_root: ...
save path declared vs actual inconsistent (mismatch) for aikagi-2/aether: declared='saves/aikagi-2/aether' -> 'saves/aikagi-2/aether'; actual='saves/aikagi-2/aether-actual' -> 'saves/aikagi-2/aether-actual'
```

## 6. 迁移

v1 → v2：

- 所有 config 文件 `schema_version: 1` → `2`（defaults/hosts/games 都检查）。
- 每个 game.hosts 条目补 `save_root_actual: null`；原有 `save_root` 保留为声明值。
- v1 文件仍可直接被 `ConfigStore` 读取：内存中 `migrate_document` 自动补字段并记录 `store.migrations`；不会改写源文件。
- `python -m x55platform migrate-config --source <old> --output <new>`：读取全部 JSON，迁移写 `<new>`，再以 `ConfigStore(new)` 验证；源目录不动；目标非空需 `--overwrite`，且只覆盖自有 JSON 布局；源/目标同目录拒绝。
- schema 未知（如 3、`true`）拒绝；v2 幂等。

## 7. 实机验证要求（未来）

仅填 `save_root_actual` 还不够：必须来自可复查的观察，例如：

1. 启动游戏，记录 start 前 `save_root`/`save_root_actual` 目录状态与临时备份策略；
2. 走**原生游戏 SAVE**（不重放/不伪造）写出真实存档，记录写入路径、mtime、大小、hash；
3. 核对与声明的 `save_root` 是否 canonical 一致；若不一致（例如 Windows 实测指出《樱之刻》声明与真实不同），修正配置而不是放宽校验；
4. 填入 `save_root_actual`，`validate` 通过后才允许 `save_write` 实验；正式存档仍需备份/隔离副本；
5. symlink/挂载映射：用实机 `readlink -f`/stat 记录真实路径并配置 `base_dir`/resolver；offline 的 `PathResolver`/junction 测试只是验证算法，不代替实机。

`drafts/` 全部 `save_root=null`、`save_root_actual=null`，未做任何写档许可；Ren'Py 的 `save_root_candidate` 只是 `run.sh --savedir` 的静态推导，不是实测结果。

## 8. 测试索引

`tests/test_save_paths.py`（15 项）：

- 尾斜杠、`.`、`..`、重复斜杠、反斜杠→同一 canonical；
- duplicate、overlap、case_collision；
- `save_root_actual` 与声明的尾斜杠/`..` 等价 → verified；mismatch/overlap/跨宿主冲突拒绝；
- 跨游戏父/子 root 冲突；
- virtual symlink 别名冲突与 declared/actual 同 real 身份；
- NTFS directory junction 实际文件系统 `realpath` 验证（无管理员权限环境也可创建；失败时 skip）；
- declared-only 不构成写档许可；`migrate` 测试在 `test_migration.py`。
