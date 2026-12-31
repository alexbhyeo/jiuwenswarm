---
id: F_20261226_1128_game-lab-blender-refine
title: 游戏工坊实验室——模型精修卡片：模型清理、动作合并（Blender 可选）
type: F
author: alexbhyeo
author_email: alexbhyeo@users.noreply.github.com
created: 2026-12-26 11:28
updated: 2026-12-26 12:13
designs:
  - D-20261116-1047-game-workshop-lab
modules:
  - jiuwenswarm/server/runtime/game
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/server/runtime/director
  - jiuwenswarm/common/schema
  - jiuwenswarm/common/config_panel
  - jiuwenswarm/channels/web/frontend/src/features/game
  - jiuwenswarm/channels/web/frontend/src/features/settings
files:
  - jiuwenswarm/server/runtime/game/game_glb.py
  - jiuwenswarm/server/runtime/game/game_item_blender.py
  - jiuwenswarm/server/runtime/game/blender_scripts/refine_model.py
  - jiuwenswarm/server/runtime/game/game_manager.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/director/gateway_forwarding.py
  - jiuwenswarm/common/schema/message.py
  - jiuwenswarm/common/config_panel/config_set_handlers.py
  - jiuwenswarm/channels/web/frontend/src/features/game/gameApi.ts
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/GameLabCanvas.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/GameLabActionsContext.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/labFlow.ts
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/labTypes.ts
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/gameLab.css
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/nodes/GameRefineNodes.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/nodes/GameMeshyNodes.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/nodes/GameModelPartNode.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/labLighting.ts
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/modelViewerJsx.d.ts
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/nodes/LightingToggle.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/nodes/ModelViewerModal.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/nodes/SkeletonModelViewer.tsx
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/agent/AgentSettings.tsx
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/agent/definition.ts
  - jiuwenswarm/channels/web/frontend/src/features/settings/services/settingsContract.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/gameLabFlow.test.mjs
  - tests/unit_tests/server/runtime/test_game_refine.py
---

# 游戏工坊实验室——模型精修卡片：模型清理、动作合并（Blender 可选）

## 背景

Meshy 图转3D、绑定、动作库已经能做出带骨骼和动作的角色（见
[F_20261225_2235_game-lab-meshy-motion](F_20261225_2235_game-lab-meshy-motion.md)），
但产出离"直接放进游戏"还差几步：模型的尺寸、朝向、落地位置不统一；每个动作库
产出是一个单独的 GLB，同一个角色的多个动作散在多个文件里。

本特性用 Blender（[Python API](https://docs.blender.org/api/current/index.html)）
在 Meshy 的步骤之间补一层本机精修，并要求**没有安装 Blender 时卡片仍然可用**。

## 方案

新增两张卡片：模型清理放在工具栏"模型"菜单，动作合并放在"动画"菜单。
每张卡片提交时选一个引擎，占位素材 `params.engine` 记录选择：

| 卡片 | 有 Blender | 没有 Blender |
|---|---|---|
| 模型清理 `blender_cleanup` | Blender：合并重复点、去掉小碎片、统一法线 + 摆正 | 内置：只摆正（不修复网格） |
| 动作合并 `action_merge` | 内置 GLB 合并 | 内置 GLB 合并 |

"摆正"指：绕竖直轴旋转 0/90/180/270°、缩放到指定身高（或保持原尺寸）、脚底落到
地面、水平居中。

### 后端

- `game_item_blender.py`：查找 Blender（设置里的 `BLENDER_PATH`，否则 `PATH` 与各平台
  默认安装位置：macOS `/Applications`、Windows `Program Files/Blender Foundation`、
  Linux `/usr/bin` 等）；`BLENDER_ENABLED` 为空视为开启。`run_blender_job` 以
  `blender -b --factory-startup -noaudio --python-exit-code 3 --python refine_model.py -- job.json`
  运行，最多 2 个并发、600 秒超时（超时会杀掉进程），从结果文件读输出。卡片只传预设选项，
  不会把调用方提供的 Python 交给 Blender 执行。
- `blender_scripts/refine_model.py`：只在 Blender 里运行。`cleanup` 用 bmesh 做
  `remove_doubles`（距离为模型尺寸的 1e-5）、删除少于 0.2% 面数的碎片、
  `recalc_face_normals`，再变换顶层对象；未绑定的网格把变换烘焙进顶点。
- `game_glb.py`：纯 Python + numpy 的 GLB 读写。
  - `merge_actions`：按节点名把其它 GLB 的动画通道重定向到第一个 GLB，复制采样器
    数据进它的缓冲区；第一个 GLB 的网格、贴图、蒙皮按原字节保留。重名片段加 ` (2)`，
    没名字的片段取素材的 `action_names`。骨骼名完全对不上时报 `SKELETON_MISMATCH`。
  - `normalize_transform`：新增一个根节点包住整个场景来摆正，不改网格数据，因此对绑定、
    带动画的模型同样适用。绑定模型按绑定姿势（`J·IBM` 蒙皮）计算包围盒。
  - `glb_stats`：三角面、顶点、骨骼数、动作片段、身高、文件大小。
- `game_manager.py`：
  - `game.blender.status`：返回检测到的 Blender（路径、版本）。
  - `game.assets.blender_cleanup`、`game.assets.action_merge`：提交。
  - `game.assets.refine_check_status`：轮询。
  - 任务以 `asyncio.Task` 在后台运行，登记在 `_refine_jobs`，占位素材的 stage 为 `local`。
  - 服务重启后找不到任务时，判卡片失败，提示重新提交。
  - 结果素材的 `params` 记录引擎、选项和统计（三角面、骨骼数、动作片段、身高）。
  - 动作合并的结果沿用第一个模型的 `meshy_rig`，之后的 Meshy 动作卡片可以直接复用这次绑定。
  - 模型清理的结果不带 `meshy_task_id`，因为编辑过的模型已经不是那个 Meshy 任务，绑定时会重新上传。
- 设置：`BLENDER_ENABLED`、`BLENDER_PATH` 加入 `config_set_handlers` 的环境变量映射，
  保存后无需重启即生效。

### 前端

- `nodes/GameRefineNodes.tsx`：两张卡片。卡片显示当前引擎（`game.blender.status`，
  每页只请求一次），没有 Blender 时"修复网格"选项置灰并说明原因。动作合并的 `model`
  端口接受多条连线（连线顺序即输入顺序，第一个提供网格和骨架）。
- `GameLabCanvas.tsx`：Meshy 卡片的 `pollMotion`/`startMotion` 增加 `refine` 参数，
  改走 `refine_check_status`；挂载时恢复轮询。
- `labFlow.ts`：两张卡片加入 `CARD_BY_SOURCE` 并还原卡片设置；动作合并的多个输入取
  `reference_asset_ids`。
- 模型节点新增 `skinned`、`hasClips`，由 `params.joints`、`params.clips` 推出（`modelRigFlags`）。
  精修产出可能带骨骼也可能不带，不能只看 `source`。
- 设置页"Blender 模型精修"一行：开关、检测结果（版本号或未找到）、路径（自动查找或
  自定义）、修改路径、改回自动查找、重新检测。

## 取舍

- **动作合并不用 Blender。** 动作合并只需要搬运动画通道。纯 GLB 合并能原样保留网格和贴图，
  不经过 Blender 导入导出这一圈，耗时约 1 秒，并且在没有 Blender 的机器上同样可用。
  Blender 5.x 的 slotted actions 也会让"把别的文件的动作挂到这副骨架上"变复杂。
- **不做减面/LOD 卡片（2026-12-26 用户决定移除）。** 初版有一张"减面 / LOD"卡片：
  Blender Collapse 减面、可一次产出三档 LOD，没有 Blender 时改用 Meshy 重拓扑。
  用户确认不需要这项能力后整体移除，包括 Blender 脚本的 `decimate`、Meshy 重拓扑回退和
  LOD 多产出的相关逻辑。需要降面时仍可用图转3D 的面数选项或 Tripo 拓扑重构卡片。
- **Blender 自动绑定没有做。** Blender 只能自动算权重（Automatic Weights），不能自动
  摆放骨骼；按网格形状估算关节只适合标准 A 姿势人形。绑定继续交给 Meshy/Tripo，
  Blender 卡片的定位是在绑定前后处理模型。
- **没有 Blender 时，清理卡片只做摆正。** 合并重复点、删碎片都要改网格拓扑，纯 Python
  做不好；摆正只需要改节点变换，可以无损完成。

## 验证

单元测试（`tests/unit_tests/server/runtime/test_game_refine.py`，23 个）：

- GLB 工具：统计、按骨骼名合并（含重名、无名片段、骨架不一致、无骨骼底模、少于两个输入）、
  非 GLB 拒绝、摆正（未绑定与绑定两种，旋转 90° + 1.7 米、高度 0 保持尺寸）。
- 查找 Blender：设置路径、开关关闭、路径不存在、默认安装位置、版本检测、脚本失败的报错。
  这几项用假 Blender 可执行文件，只在 POSIX 上运行。
- 卡片：
  - 没有 Blender 时清理走内置；有 Blender 时走 Blender。
  - 动作合并：成功时保留 `meshy_rig`；需要至少两个模型；失败时清除占位素材。
  - 服务重启后任务丢失时判失败。
  - 引擎状态 RPC。
- 真实 Blender（未安装时跳过）：清理到 1 米、落地并居中。

前端：`npm run test:game-lab-flow` 20/20（含模型清理设置还原、动作合并多输入和骨骼标记）；
`test:i18n-locales` 8/8；`tsc` 通过。后端 `tests/unit_tests/server/runtime/ tests/unit_tests/common/`：
3248 passed，94 skipped。

真实环境（2026-12-26，macOS arm64，Homebrew 安装的 Blender 5.3.1，my_game 工程）。
移除减面卡片并重启服务后复测：清理 Si Tanggang 到 1.7 米（Blender，2.1 秒）、合并其绑定与
动作库产出（2 段，1.3 秒）均成功，`game.assets.blender_decimate` 返回 METHOD_NOT_FOUND。
移除前的完整运行：

- 有 Blender（WebChannel RPC）：
  - 清理 Hang Tuah 图转3D 到 1.8 米，用时 2.1 秒，合并了 6549 个重复点。
  - 合并 Hang Tuah 与 Hang Jebat 的动作库产出，得到 4 段动作，用时 1.1 秒。
- 通过设置 RPC 关闭 Blender（无需重启即生效）后：清理走内置，1.7 米，用时 1.1 秒；
  动作合并仍可用。
- 网页实验室（Playwright）：模型清理、动作合并都在卡片上点击提交并成功；合并产出带
  "骨骼动画"标记并播放动作。设置页显示"已找到 Blender 5.3.1 / 路径：自动查找"。

## 模型预览光照开关（2026-12-26）

用户反馈 Meshy 图转3D 的模型"没有光照效果"。检查 GLB：材质是普通的 PBR（metallic 0、
roughness 0.8、只有颜色贴图），带法线，本身能受光；看起来平，是因为实验室缩略图和大图
用的是 `<model-viewer>` 默认的 neutral 环境光，各方向均匀，没有主光和阴影。所以没有改
模型文件，也没有用 Blender，只调整了预览。

- `lab/labLighting.ts`：实验室级的"模型光照"开关，存在 localStorage
  （`jiuwen.gameLab.modelLighting`，默认开），用 `useSyncExternalStore` 让页面上所有预览同步。
- 开启时，`<model-viewer>` 使用一张在浏览器里用 canvas 画出的等距柱状环境图：右上前方一盏暖色主光、
  左侧一盏冷色补光、背后一盏轮廓光，并设 exposure 1.2、地面软阴影。
  内置的 legacy 环境实测几乎和 neutral 一样平，所以不用。
  关闭时恢复 neutral 环境，无阴影，用来核对贴图原色。
- 绑定或带动作的模型走 three.js 预览（`SkeletonModelViewer`）：开启时用主光 + 补光 + 半球光，
  关闭时只用均匀的半球光。缩略图静帧缓存的键里加入了光照状态，切换后会按新光照重新出图。
- 开关有两处：画布左侧工具栏底部的灯泡按钮，以及大图弹窗右上角；两处共享同一个状态。
- 验证：`tsc` 通过，`test:i18n-locales` 8/8，`test:game-lab-viewer-slots` 4/4，
  `test:game-lab-flow` 20/20。在 my_game 实验室用 Playwright 对比了 Hang Tuah 图转3D 与
  绑定模型的大图：开启时脸、手臂、衣褶有明暗并有地面阴影，关闭时恢复原来的平光；
  在弹窗里切换后，工具栏状态与 localStorage 同步变为 off。

## 遗留与限制

- 实验室助手还没有精修工具（模型清理、动作合并）。
- 第 2、3 阶段未做（减面/LOD 已按用户决定移除，不再计划）：游戏导出预设（Unity/Godot/Web、Draco、FBX）、贴图压缩与烘焙、
  权重修复（每点最多 4 根骨骼）、动作修整、体素重拓扑。
- 本地任务只保存在进程内存里，服务重启会中断正在运行的精修（卡片判失败，需要重新提交）。
- 动作合并只按骨骼名匹配，不检查身体比例。不同角色的动作合到一起时，髋部位移可能和体型不符。
