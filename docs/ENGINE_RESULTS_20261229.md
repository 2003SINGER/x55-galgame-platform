# X55 引擎测试记录与独立补丁

2026-12-29 · Powkiddy X55 · RK3566 / Mali-G52 · ROCKNIX ARM64 Linux

本页区分掌机部署、单独补丁和上游已合入的代码。复核时，前端正式集合有 KRKR 29、YU-RIS 13、Artemis 11、Majiro 11 个入口，另有 52 个混合 TEST 入口。不同入口可能使用同一作品、不同宿主或不同运行时。以下按测试批次报告，不能把入口相加作为通关数量。

## YU-RIS

上游已合入 [Linux PAC 路径发现](https://github.com/NotFaceGUI/yuris-kernel/pull/15) 和 [无影片时的播放状态](https://github.com/NotFaceGUI/yuris-kernel/pull/16)。[Mali shader 修复](https://github.com/NotFaceGUI/yuris-kernel/pull/17) 在本次核对时仍开放。

[图层遍历优化与两项回归](https://github.com/2003SINGER/yuris-kernel/commit/d801633e8c947f7ebd1ced2dde11e4d73b6a8728) 基于 v2-rewrite 的 cc8a4d57。组发现阶段略过没有子层的普通图像，绘图阶段直接处理叶节点。可用 `cargo test --locked -p yu-gfx --test frame_cost` 检查透明度和嵌套组顺序，本次 6 通过、1 项手动性能测试忽略。

在同一作品的三个固定步长回放中，每个场景按 AB、BA、AB 交错。两边共用 Mali 修复和 Wayland 退出兼容设置，只有 B 启用图层优化。下表为每步均值，降幅按配对百分比取平均。

| 场景 | 步数/轮 | A work (ms) | B work (ms) | 降幅 |
|---|---:|---:|---:|---:|
| s04 | 3600 | 31.775 | 30.541 | 3.88% |
| s05 | 9000 | 35.152 | 33.995 | 3.29% |
| s10 | 5200 | 38.604 | 37.157 | 3.75% |

9 对末帧和 4 对中间帧 PNG 一致。未测可见新画面率，不能据此换算 FPS。仅加 shader 修复时能完成回放，但退出仍出现 139。

[掌机开发线 mainline7](https://github.com/2003SINGER/yuris-kernel/tree/431b27bfca3a022a41ebb033b5f94eb125aa004d) 另含指纹匹配的 VM 快速路径、帧复用和 FPS 显示。历史 mainline6 批次有 16 个作品入口，其中 15 个新增入口通过首帧检查。一组实时等待场景中，mainline4 到 mainline6 的复用签名耗时从约 710 降至 113 μs/帧。该结果只描述签名计算。排查画面未更新时可用 `X55_REDRAW=off` 对照。

## Artemis-compat

WSL 首轮按 15 款样本测试，13 款到标题。另有一款在初始化阶段停止，一款旧格式无法读取。后续 X55 独立批次有 4 款从标题进入正文。不同批次的样本可能重叠。

以下每项从 f5b0c73 独立派生，均含合成回归用例。各自在 Linux 无窗口配置下通过 35/35 项 CTest。掌机整合版的游戏结果不能直接归给单个分支。

| 改动 | 测试重点 |
|---|---|
| [V2 检查点的可选回调](https://github.com/2003SINGER/artemis-compat/commit/be03539380e8ffa6fa9754717371302ee677c22d) | 未注册回调时保存、改值、回读。原生与旧格式保留恢复回调要求 |
| [跨行 IET 标签](https://github.com/2003SINGER/artemis-compat/commit/04db805b18e5c2dfcd617f233824b5a04a3d1611) | 等号两侧空白、属性顺序与后续 stop |
| [间接引用和动态下标](https://github.com/2003SINGER/artemis-compat/commit/8653f0a7c90a8ec4b7507352344dd3520b10cbcb) | 计算变量名和带点键的表达式 |

从任一提交的仓库根目录运行以下命令。每个分支使用独立或重新配置的构建目录。

```sh
cmake -S . -B build -DARTC_BUILD_TESTS=ON -DCMAKE_BUILD_TYPE=Release
cmake --build build -j4
ctest --test-dir build --output-on-failure
```

## KiriKiri SDL2

以下改动均直接基于 16a55558a。对照数据来自此前的同补丁实验，测试范围各不相同。

| 改动 | 证据与边界 |
|---|---|
| [内存换算](https://github.com/2003SINGER/krkrsdl2/commit/7afae207f9386fdae440a6d377fa0a238f1290c0) | Windows 和 QEMU ARM64 各测 9 个输入。2048 MiB 起原有符号乘法可能溢出。修复会改变自动缓存预算，需在低内存设备复测 |
| [显式项目路径](https://github.com/2003SINGER/krkrsdl2/commit/0dee846d7681191c7a600e3e30e9c037f17ed75c) | 9 种启动探针通过。无效路径仍回退到自动发现，需核对期望行为 |
| [局部纹理上传](https://github.com/2003SINGER/krkrsdl2/commit/27b41e2ad4ff7744ca137278a57977ce067dd24a) | SDL 软件渲染隔离测试中，指定 7×3 偏移区域的错误像素从 21 降至 0。待测纹理重建、缩放和实际 GPU |
| [AArch64 JPEG NEON](https://github.com/2003SINGER/krkrsdl2/commit/b52a7e4d50d337ef4167a14d115c880dcc801cf6) | QEMU 组件对照中 24 张合成图的 RGB 输出一致。尚缺完整 ARM64 工程集成与真机速度对照 |

掌机专用版另有 17 项测试入口与后续样本。最近一次 KAG 兼容实验验证了标题、两句中文及退出。公开分支未包含该游戏的文字绘制兼容层。

## Majiro 与平台

在一个样本上，ARM64 宿主完成标题、新游戏、存档、退出进程、重启和冷读档。测试时同时保留脚本写入状态和缩略图像素，再核对同一句正文和槽位图。单独恢复脚本状态会导致缩略图复制失败。该实验使用宿主检查点，未验证原版存档互通、音频或影片。

本仓库运行 `python run_tests.py -q` 通过 143 项离线测试。游戏运行结果来自独立的掌机环境，仓库未附游戏数据、存档或设备日志。
