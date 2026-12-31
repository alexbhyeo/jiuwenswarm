---
id: F_20261227_1847_game-lab-wheel-spin
title: 游戏工坊实验室——摩天轮旋转卡片与动画模型自动播放
type: F
author: alexbhyeo
author_email: alexbhyeo@users.noreply.github.com
created: 2026-12-27 18:47
updated: 2026-12-27 18:47
designs:
  - D-20261116-1047-game-workshop-lab
modules:
  - jiuwenswarm/server/runtime/game
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/server/runtime/director
  - jiuwenswarm/common/schema
  - jiuwenswarm/channels/web/frontend/src/features/game
files:
  - jiuwenswarm/server/runtime/game/blender_scripts/wheel_spin.py
  - jiuwenswarm/server/runtime/game/game_item_blender.py
  - jiuwenswarm/server/runtime/game/game_glb.py
  - jiuwenswarm/server/runtime/game/game_manager.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/director/gateway_forwarding.py
  - jiuwenswarm/common/schema/message.py
  - jiuwenswarm/channels/web/frontend/src/features/game/gameApi.ts
  - jiuwenswarm/channels/web/frontend/src/features/game/GameRail.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/GameLabCanvas.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/GameLabActionsContext.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/labFlow.ts
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/labTypes.ts
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/modelViewerJsx.d.ts
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/nodes/GameRefineNodes.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/nodes/GameModelPartNode.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/nodes/ModelViewerModal.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/gameLabFlow.test.mjs
  - tests/unit_tests/server/runtime/test_game_refine.py
---

# 游戏工坊实验室——摩天轮旋转卡片与动画模型自动播放

## 背景

sg_building 项目里 Tripo 生成的新加坡摩天观景轮是一整块网格（约 145 万三角面、825 个碎块），转轮、支架、
底座和树连在一起，没法直接让转轮转起来。生成的转轮本身也有缺陷：辐条参差、部分断开，轮毂处杂乱，
吊舱 19～20 个（真实的新加坡摩天观景轮是 28 个）。另外，未绑定骨骼的模型即使带动作，大图和侧栏缩略图
（`<model-viewer>`）也不会播放。

## 方案

### 摩天轮旋转卡片（`wheel_spin`，模型菜单，需要 Blender）

`game.assets.wheel_spin` 走精修任务框架（占位素材 + `refine_check_status`），Blender 无界面运行固定脚本
`blender_scripts/wheel_spin.py`（`run_blender_job` 新增 `script` 参数，默认仍是 `refine_model.py`）：

1. **测量**：上部顶点 PCA 得转轮平面，法向即转轴（须接近水平，否则报"没有找到竖直的转轮"）；
   先拟合外圈、再只拟合最密的轮圈，最后用均值漂移落到轮毂圆盘上（生成模型的各圈并不同心，以轮毂为准，
   这样新转轮与原有横梁对齐）。吊舱按"与轮圈颜色不同且有饱和度"的面识别，半径取中位数，数量取吊舱带
   角度分布的频谱峰。
2. **去掉旧转轮**：转轮厚度范围内、底座以上、不是绿色/棕色（树）的面；轮毂下方紧贴轮圈外侧的支腿保留。
3. **新转轮**（按吊舱半径等比缩放）：轮毂与法兰、两侧交叉拉索辐条、双层桁架轮圈（光滑圆环 + 之字斜撑 +
   横向连杆）、每个吊舱一对支架和销轴。吊舱沿用模型顶部那一个（按位置截取，排除贴着轮圈一侧的白色轮圈
   残片），所有吊舱共享一份网格。
4. **动画**：转轴节点每 `period` 秒转一圈（12 个线性关键帧，匀速）；`level` 时每个吊舱反向转动保持水平。
   Blender 每个物体导出一段动作，后端用新增的 `game_glb.merge_clips` 合成一段 `spin`。

卡片选项：吊舱数量（按模型 / 16 / 20 / 24 / 28 / 32 / 40）、转一圈 10 / 15 / 20 / 30 / 60 秒、吊舱保持水平。
产出 params 记录 `capsules`、`capsules_model`、`period`、`level` 与 `clips`，画布重建时卡片设置可还原。
没有 Blender 时提交即返回 `BLENDER_UNAVAILABLE`，卡片上提示并禁用按钮。

### 动画模型自动播放

`<model-viewer>`（大图、未绑定模型的卡片缩略图、创作面板侧栏缩略图）加 `autoplay`。带 `clips` 的产出
本来就走 three.js 查看器（`SkeletonModelViewer`）播放第一段动作。

## 验证（2026-12-27）

- 后端：`tests/unit_tests/server/runtime/test_game_refine.py` 新增 5 项（选项校验、`merge_clips` 合并与拒绝
  静态模型、无 Blender 报错且不留占位、假 Blender 产出单段 `spin`），游戏相关单测 153 项通过。
- 前端：`npx tsc --noEmit` 通过；`npm run test:game-lab-flow` 22 项（新增摩天轮卡片还原 1 项）、
  `test:i18n-locales` 通过。
- 真实运行：sg_building 的摩天观景轮（gasset_875b9177）经卡片 12 秒完成：模型里识别到 20 个吊舱，按选项
  建 28 个；去掉旧转轮约 88 万面，产出约 96 万三角面、单段 `spin`（20 秒）。Blender 渲染 0、1/8、1/4 圈：
  转轮匀速转动、吊舱始终水平，支腿、横梁、底座、树木完整；实验室大图播放 `spin（20.0 秒）`，间隔 3 秒的
  两张截图约 6 万像素不同。

## 遗留

- 测量规则按竖直转轮、吊舱有颜色的卡通摩天轮调过，只在这一个模型上实测；其他造型（吊舱与轮圈同色、
  转轮倾斜）可能识别不到吊舱，此时只建转轮不放吊舱。
- 新转轮为程序生成的白色材质，没有沿用模型贴图；吊舱沿用模型贴图。
- 产出仍保留 Tripo 的高面数底座和树木（约 96 万三角面），放进游戏前需另行减面。
