# x55-galgame-platform

[查看 X55 引擎测试记录与独立补丁（2026-12-29）](docs/ENGINE_RESULTS_20261229.md)

面向 **ARM64 Linux / ROCKNIX 掌机（如 Powkiddy X55）** 的视觉小说多引擎运行底座与存档安全管理框架（离线工程原型）。

> 说明：本仓库**不包含**任何游戏本体、封包资源、封面图片或个人存档，仅包含通用配置 Schema、路径安全检查、文件锁、手柄输入策略参考实现与只读审计工具。

## 核心特性

1. **Schema v2 存档路径安全门禁（`x55platform/`、`spec/`）**
   - 严格区分声明路径（`save_root`）与实测落盘路径（`save_root_actual`）。
   - `PathResolver` 规范化路径、检测目录重叠与软链逃逸；未核实真实写路径前硬拦截写入，防止跨引擎/跨宿主误覆盖正式存档。
2. **真 OS 顾问文件锁（Single-Instance Lock）**
   - 跨平台使用 `fcntl.flock`（Linux/macOS）与 `msvcrt.locking`（Windows）+ JSON sidecar，支持并发争抢检测与孤儿/过期锁识别。
3. **跨语言手柄输入策略头文件（`cpp/include/x55/input_policy.hpp`）**
   - 零依赖 C++17 Header-Only 实现，与 Python 参考实现通过 **24 组共享测试向量（0 偏差）** 校验。
4. **ROCKNIX 只读审计工具（`tools/`）**
   - 提供真机环境只读审计脚本，不修改掌机现有游戏入口或存档。

## 快速验证（离线，无需掌机）

要求：Python 3.10+（仅标准库，无需 `pip install`）。

```bash
python run_tests.py
```

本地整理版验证结果：`143/143` 单元测试通过（`0` 失败、`0` 错误、`0` 跳过）。

## 目录结构

```text
x55-galgame-platform/
├── x55platform/     # 核心配置加载、PathResolver、文件锁、输入策略、诊断与 CLI
├── cpp/             # C++17 Header-Only 输入策略头文件与共享向量校验器
├── spec/            # 配置 Schema 与共享测试向量
├── config/          # 通用默认配置、宿主定义与示例条目
├── tools/           # ROCKNIX 只读审计脚本
├── docs/            # 架构、存档模型、回滚与实机计划文档
├── tests/           # 143 项单元测试
└── run_tests.py     # 测试入口
```
