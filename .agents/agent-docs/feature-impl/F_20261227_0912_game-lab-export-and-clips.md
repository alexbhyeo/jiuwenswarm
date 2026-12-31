---
id: F_20261227_0912_game-lab-export-and-clips
title: 游戏工坊实验室——导出到游戏、动作编辑、大图动作选择与拓扑重构目标面数
type: F
author: alexbhyeo
author_email: alexbhyeo@users.noreply.github.com
created: 2026-12-27 09:12
updated: 2026-12-27 09:12
designs:
  - D-20261116-1047-game-workshop-lab
modules:
  - jiuwenswarm/server/runtime/game
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/server/runtime/director
  - jiuwenswarm/common/schema
  - jiuwenswarm/channels/web/frontend/src/features/game
files:
  - jiuwenswarm/server/runtime/game/game_export.py
  - jiuwenswarm/server/runtime/game/game_glb.py
  - jiuwenswarm/server/runtime/game/game_item_mesh_ops.py
  - jiuwenswarm/server/runtime/game/game_lab_chat.py
  - jiuwenswarm/server/runtime/game/game_manager.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/director/gateway_forwarding.py
  - jiuwenswarm/common/schema/message.py
  - jiuwenswarm/channels/web/frontend/src/features/game/gameApi.ts
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/GameLabCanvas.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/GameLabActionsContext.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/labFlow.ts
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/labTypes.ts
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/gameLab.css
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/nodes/GameToolNodes.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/nodes/GameMeshOpNode.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/nodes/GameMeshyNodes.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/nodes/SkeletonModelViewer.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/gameLabFlow.test.mjs
  - tests/unit_tests/server/runtime/test_game_clip_export.py
---

# 游戏工坊实验室——导出到游戏、动作编辑、大图动作选择与拓扑重构目标面数

## 背景

把 sg_game 的城市精灵放进外部游戏 Lion City Tycoon V3 时，暴露出四处缺口：

- 实验室做好的模型没有办法按游戏要求的文件名（如 `SP03.glb`）放进游戏工程，也没有办法事先检查是否符合游戏预算；
- 片段名只能在动作卡片上设置，不能删除、调整顺序，也不能去掉向前的位移；
- 大图只播放第一段动作，合并后的其它片段看不到；
- Tripo 拓扑重构没有可选项，游戏要求每个角色 10k–15k 三角面，sg_game 现有模型约 50k。

## 方案

### 导出到游戏（`game_export`，模型菜单）

- 检查项：三角面上限、文件大小上限、骨架（不检查 / 已绑定 / Mixamo）、必需动作名（逗号分隔，不区分大小写）。
  上限预设：三角面 不限 / 5k / 10k / 15k / 20k / 30k / 50k / 60k / 80k / 100k，文件 不限 / 2 / 3 / 5 / 10 / 15 / 20 / 30 / 50 MB；
  新卡片默认 60k 三角面、15 MB（2026-12-27 修订：原默认 15k / 5 MB、最高 50k / 20 MB，Tripo 2D 转 3D 的
  高精度角色带动作和道具约 52k 三角面、13 MB，默认值下无法通过）。
  Mixamo 规则要求核心骨骼（`MIXAMO_CORE`：Hips、Spine、Head、双臂、双腿）齐全，允许 Meshy 附带的
  `headfront` 等辅助骨骼（游戏自带的 Xiaoyou 也有这根骨骼）。
- RPC：`game.assets.export_check`（只检查）、`game.assets.export`（检查后复制）。复制规则：
  - 企业版拒绝（`NOT_AVAILABLE`）；
  - 目标必须是用户目录下已存在的文件夹的完整路径；
  - 文件名只允许 `[A-Za-z0-9_.-]` 并以 `.glb` 结尾；
  - 已有同名文件时，未勾选覆盖则返回 `EXISTS`；
  - 先写临时文件再 `os.replace`，保证原子替换。
- 检查未通过时仍允许导出，按钮文案变为"仍然导出（有未通过的检查）"。导出记录写入源素材的 `params.exports`
  （保留最近 10 条）。卡片不产出素材，所以重流程图时不会还原。

### 动作编辑（`clip_edit`，动画菜单）

- `game.assets.clips` 读出片段名和时长。卡片上每段可以改名、取消勾选删除、上下移动、勾选"原地"。
- `game.assets.clip_edit` 走精修后台任务框架，产出新模型 `· 动作编辑 N 段`，沿用源素材的 `meshy_rig` 和
  `skeleton`，并记录 `clip_plan`。
- `game_glb.edit_clips`：按计划保留、排序、改名（重名加后缀）。"原地"把骨架根骨骼（没有上级骨骼的关节，
  人形即 Hips）的平移关键帧水平分量固定为第一帧，保留上下起伏；CUBICSPLINE 的切线同步处理。
  删除的片段数据留在缓冲区里，不再被引用（动作数据相对贴图很小）。

### 大图动作选择

`SkeletonModelViewer` 交互模式下读取全部片段，左上角下拉选择要播放的片段（显示时长）。缩略图仍只播第一段。

### 拓扑重构目标面数

`mesh/decimate` 请求可带 `face_limit`（Tripo 文档：三角面 500–20000，省略为自适应）。卡片预设 20k、15k、10k、5k、2k
或自动；值记入占位素材和结果素材的 `params.face_limit`，重流程图时卡片还原。实验室助手的 `mesh_decimate` 工具新增
可选 `face_limit`。

### 动作合并：父级坐标系转换（缺陷修复）

试点中发现：Meshy 动作库 GLB 的 `Armature` 节点绕 X 轴旋转 90°，文字转动作 GLB 没有。原来按骨骼名直接复制
通道，导致文字转动作片段的 Hips 位置和朝向落在错误的坐标系里，角色在大图里错位、变大。现在 `merge_actions`
比较同名骨骼在两份文件里的父级世界矩阵，不同则把该骨骼的平移、旋转关键帧换算到底模的父级坐标系（缩放不变），
并单独给这条通道建采样器；子骨骼的局部关键帧不受影响。

## 验证

- `tests/unit_tests/server/runtime/test_game_clip_export.py`（25 个），覆盖：
  - 片段信息、改名删除排序、原地（水平位移归零、保留上下起伏）、无效计划拒绝；
  - 动作编辑卡片端到端（沿用绑定记录）及无效输入拒绝；
  - 导出检查各规则、核心骨骼规则允许辅助骨骼、规格参数校验；
  - 导出写入与记录、不覆盖、六种目标非法情形、企业版拒绝；
  - 拓扑重构请求体只在选择时带 `face_limit`，处理器校验并记录，助手透传；
  - 合并时父级坐标系不同的根骨骼关键帧换算。
- 后端 `tests/unit_tests/server/runtime/ tests/unit_tests/common/` 全部通过；前端 `tsc`、`test:game-lab-flow` 21/21
  （新增动作编辑还原与拓扑重构面数还原）、`test:i18n-locales`、`test:game-lab-viewer-slots` 通过。

## Huat Spirit 试点（2026-12-27）

在 sg_game 中用卡片完成：
1. Meshy 图转3D：A 姿势、10000 面、带贴图；
2. Meshy 绑定：双足；
3. 动作库：Idle、Wave One Hand；
4. 文字转动作：撒金币后举手欢呼，4 秒，片段名 `cast`；
5. 动作合并；
6. 动作编辑：改名为 idle、wave、cast，全部原地；
7. 导出到游戏：写入 `lion-city-tycoon-v3/assets/cast/SP03.glb`。

检查全部通过：10000 三角面、3.66 MB、28 根 Mixamo 骨骼、三个必需动作齐全。这条链路的卡片放在 sg_game 实验室画布最下方。
大图里 cast 片段在修复合并后正常居中播放。

游戏工程的配套改动（在 lion-city-tycoon-v3 仓库，未提交）：
- `src/cast/index.js` 的 stock 列表加入 SP03；
- `src/cast/supplied.js` 新增 `spiritClips`：带骨骼的精灵按动作名播放片段，未知动作回到 idle，切换时 0.25 秒交叉淡化，
  不再走给玩家用的 `biped`（那条路径会给模型加背包）；
- 精灵的 cast 持续时间取 cast 片段时长（`root.userData.castSeconds`），原来固定 1 秒；
- 游戏自带的 147 个单元测试通过。

游戏内对比：同一局（seed 16），Huat Spirit 作为玩家 0 的伙伴，960×540、headless Chromium、SwiftShader 软件渲染。

| 版本 | Huat Spirit 三角面 | 场景三角面 | 待机帧率 | 施法时帧率 |
|---|---|---|---|---|
| 原代码搭建 | 20088 | 139948 | 25.6 | 25.5 |
| 新模型 | 10000 | 129616 | 25.3 | 21.7 |

待机帧率基本相同。施法时的下降只来自一次 20 帧采样，需要在真实硬件上复测。
新模型呈现了精灵的真实设计，cast 动作明显；在棋盘上看起来比原版更小、更瘦，因为游戏把精灵统一缩放到同一高度，可以考虑在游戏里放大精灵。

试点中出了一次操作失误：修复合并后重做步骤时，脚本导入了没有入口保护的试点脚本，又完整跑了一遍付费链路，
在 sg_game 多出一套 Huat Spirit 产出（未放到画布上）。两次试点共消耗约 134 Meshy 积分，余额 369。

## 遗留与限制

- 导出卡片不产出素材，重流程图后不会出现。
- 动作编辑删除的片段数据仍留在文件里。
- 动作合并的坐标系换算只处理平移和旋转，不处理父级之间的缩放差异。
- 游戏内帧率只在软件渲染下测过。
