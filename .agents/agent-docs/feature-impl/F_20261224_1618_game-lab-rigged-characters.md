---
id: F_20261224_1618_game-lab-rigged-characters
title: 游戏工坊实验室——从海报做出带骨骼和动画的游戏角色
type: F
author: alexbhyeo
author_email: alexbhyeo@users.noreply.github.com
created: 2026-12-24 16:18
updated: 2026-12-24 17:20
designs:
  - D-20261116-1047-game-workshop-lab
modules:
  - jiuwenswarm/server/runtime/game
  - jiuwenswarm/channels/web/frontend/src/features/game
files:
  - jiuwenswarm/server/runtime/game/game_item_decompose.py
  - jiuwenswarm/server/runtime/game/game_manager.py
  - jiuwenswarm/server/runtime/game/game_lab_chat.py
  - jiuwenswarm/channels/web/frontend/src/features/game/gameApi.ts
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/GameLabCanvas.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/labFlow.ts
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/labTypes.ts
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/nodes/GameToModelNode.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/nodes/SkeletonModelViewer.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/nodes/viewerSlots.ts
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/gameLab.css
  - jiuwenswarm/channels/web/frontend/package.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/gameLabFlow.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/gameLabViewerSlots.test.mjs
  - tests/unit_tests/server/runtime/test_game_assets_to_model.py
  - tests/unit_tests/server/runtime/test_game_assets_animation.py
  - tests/unit_tests/server/runtime/test_game_lab_chat.py
---

# 游戏工坊实验室——从海报做出带骨骼和动画的游戏角色

## 背景

用户给出一张「City Spirits 城市精灵」海报，上面有 8 个新加坡主题角色，要求在游戏模式新建项目
`sg_game`，用实验室的处理卡片和实验室助手把每个角色做成可用于 3D 游戏的带骨骼角色，所有卡片
留在 `sg_game` 的实验室里供用户检查。卡片不够用时可以参考 Tripo3D 文档新增或改进卡片。

已有链路「图生图 → 2D 转 3D → 骨骼检查 → 自动绑定 → 动画重定向」在之前的测试工程里已经跑通，
这次实际跑 8 个角色时暴露出三个问题：

1. **2D 转 3D 的模型太重。** 不限面数时，一个 Q 版角色就有 1,463,738 个三角面、47 MB，
   绑定花了 8 分钟，绑定后 59 MB。8 个角色再加每个动画一份模型，放进实时游戏完全不可用。
   Tripo3D 绑定文档写明模型不能超过 100,000 面，但实测这个 146 万面的模型仍然绑定成功
   （78 个关节、贴图保留），所以面数限制不是绑定的硬门槛，而是游戏可用性和速度的问题。
2. **实验室助手只能调四张卡片**（分解、2D 转 3D、网格补全、拓扑重构），做不了骨骼检查、
   自动绑定、动画重定向，没法替用户把一个角色做完。
3. **同一个绑定模型的多个动画产出同名**（都叫「… · 动画」）。助手在真实对话里自己指出了这一点：
   idle 和 walk 两个产出分不清。
4. **骨骼模型缩略图大面积空白。** 每张自动绑定/动画重定向产出的模型节点都常驻一个 three.js
   渲染器（一个 WebGL 上下文）。8 个角色在画布上有 40 个这样的节点，而 Chrome 每页只保留约 16 个
   WebGL 上下文，超出时丢弃最早的：实测打开实验室后控制台出现 25 次「Too many active WebGL
   contexts」，25 个上下文丢失，大部分缩略图（连带共用上下文的普通模型缩略图）显示空白，
   用户无法在实验室里检查角色。

## 方案

### 2D 转 3D 卡片增加「面数」选项

- 卡片上新增下拉：「面数：自动（细节最多）」/「面数：适合游戏（5 万面，绑定更快）」。
  默认仍是自动，行为与之前一致。
- 选了「适合游戏」时，`game.assets.to_model` 带 `face_limit: 50000`，后端原样传给 Tripo3D
  `generation/image-to-model` 的 `face_limit` 字段；不传时请求体里没有这个字段。
- 后端校验 `face_limit` 为 20,000–1,500,000 的整数（文档建议 v3.x 不低于 20,000，v3.1 上限
  1,500,000），越界或非整数返回 `INVALID_PARAMS`，不上传源图。
- 占位素材和产出素材的 `params.face_limit` 记下面数，「生成实验室流程图」还原卡片时带回
  `faceLimit`，卡片显示当初的选择。

### 实验室助手新增三张卡片，2D 转 3D 支持 game_ready

- 新增工具 `rig_check`、`auto_rig`（`rig_type`、`spec` 可选）、`retarget_animation`
  （`animation` 默认 `preset:idle`，`animate_in_place` 默认 false），分别调用已有的
  `game.assets.rig_check` / `rig` / `retarget` 处理器并轮询到结束；工具总数从 4 变为 7。
- `image_to_model` 新增 `game_ready` 布尔参数，为 true 时带 `face_limit=50000`。
- 系统提示说明：只有用户明确要「做成带骨骼/带动画的角色」时才按「2D 转 3D（game_ready）→
  骨骼检查 → 自动绑定 → 动画重定向」顺序跑；人形预设动画只用于 biped 骨架，其它骨架用对应的
  行走预设。
- 一轮最多工具调用轮数从 6 提到 10：完整一条链就要 4 轮再加一轮总结。
- 生成图片和视频仍不在助手权限内（维持原设计的边界），文生图、图生图、纹理贴图仍由用户手动操作。

### 动画产出按动画命名

动画重定向的产出名从「… · 动画」改为「… · 动画 walk」（去掉 `preset:` 前缀），同一个绑定模型的
多个动画在素材列表和助手回复里可以区分。

### 模型缩略图改为静帧，悬停时才实时播放

- `SkeletonModelViewer` 的缩略图（非 `interactive`）不再常驻渲染器：排队取一个渲染名额
  （`viewerSlots.ts` 的 `createSlotLimiter`，同时最多 4 个），加载模型、把动画摆到 0.4 秒处、
  画一帧，转成图片后立即释放渲染器和名额；静帧按「模型地址 + 是否显示骨骼」缓存（最多 200 张），
  节点重新挂载时直接用缓存。
- 带动画的缩略图在鼠标悬停时才建一个实时渲染器播放动画，移开后释放、回到静帧。
- 点开的大图查看器（`interactive`）行为不变，始终实时渲染、可拖拽旋转。
- WebGL 创建失败或加载失败时仍回退到 `<model-viewer>`。

## 取舍

- **不在自动绑定前做本地面数预检。** 文档写了 100,000 面上限，但实测 146 万面也能绑定，
  预检会挡住其实能跑的任务。
- **不新增「裁剪」卡片。** 海报只有 951×627，每个角色约 200 像素，还被名字牌挡住下半身；
  裁剪出来的图直接转 3D 效果差。改用已有的图生图卡片以整张海报为参考，按角色位置和外观描述
  重画成白底、全身、A 字姿势的单个角色，效果更好。
- **动画重定向保持一张卡片一个动画。** Tripo3D 支持一次最多 5 个动画（`animations`），
  合成一个文件更适合引擎；但那样要改卡片的数据形状和流程图还原，这次没有做，记为遗留。
- **骨骼检查结果只作参考。** Land Guardian 的披风遮住了腿，骨骼检查判为不能绑定，
  按 biped 直接绑定仍然成功；助手在检查不通过时会先停下来问用户，而不是自作主张继续。

- **缩略图静帧而不是只渲染可见区域。** 缩放到全局时 40 个节点同时可见，只按可见性挂载仍会
  超过上下文上限；静帧对任意数量的节点都成立，代价是缩略图里的动画要悬停才播放。

## 验证

环境：macOS，本地调试服务（`make start-debug-rebuild`），Tripo3D v3 正式接口，
图像生成走 OpenRouter `google/gemini-3.1-flash-image`（MiniMax 生成过 1 张），实验室助手模型
DeepSeek `deepseek-v4-flash`。

- **sg_game 项目（`gproj_106e1332`）真实运行。** 导入海报后，8 个角色各跑一遍
  「图生图 → 2D 转 3D（适合游戏）→ 骨骼检查 → 自动绑定（biped，tripo 骨骼）→ 动画重定向
  idle / walk / run / jump（原地播放）」。其中 Land Guardian 全程由实验室助手完成
  （三轮对话），其余 7 个直接调用卡片 RPC。
  - 逐个读取 48 个 glb：8 个 2D 转 3D 模型 48,300–49,988 个三角面、4.9–6.8 MB，贴图 3 张；
    8 个绑定模型各 78 个关节；32 个动画模型都有骨骼和一段非零时长的动画
    （idle 15.37 s、walk 2.37 s、run 1.27 s、jump 2.23 s），0 个异常。
  - 每个角色 2D 转 3D 约 1.5 分钟、绑定约 0.5–1.5 分钟、每个动画约 20–35 秒；
    对比不限面数的 146 万面模型绑定用了 8 分钟。
  - 骨骼检查：7 个角色判为可绑定（biped）；Land Guardian 因披风遮腿判为不能绑定，
    助手停下说明原因并给出选项，用户确认后按 biped 绑定成功。
  - 实验室助手：一轮里连续调用 2D 转 3D（game_ready）、骨骼检查、自动绑定、两次动画重定向，
    产出名称正确回到对话；改名后的产出为「… · 动画 run」「… · 动画 jump」。
- **实验室画布。** 用「生成实验室流程图」同一个 `buildLabFlow` 还原全部卡片，另按真实结果补上
  8 张骨骼检查卡片后保存：64 张处理卡片（图生图 8、2D 转 3D 8、骨骼检查 8、自动绑定 8、
  动画重定向 32）+ 海报、8 张角色图和 48 个模型节点，共 121 个节点、120 条连线。
  在真实页面（Playwright 无头 Chromium）打开 sg_game 实验室：121 个节点全部渲染。
- **缩略图修复前后（同一页面、同一数据）。** 修复前：40 个实时画布，25 次上下文丢失，
  模型缩略图空白；修复后：0 个常驻画布、40 张静帧全部就绪、0 次上下文丢失，截图中模型和骨骼
  清晰可见；悬停一个动画缩略图时出现 1 个实时画布并播放，移开后释放。
- **自动化测试。**
  - `uv run pytest tests/unit_tests/server/runtime/ -k game`：41 passed（新增
    `test_game_assets_to_model.py` 覆盖面数透传、落在素材上、越界拒绝与请求体；实验室助手新增
    game_ready、骨骼链路、不能绑定、默认 idle 等用例；动画产出名称）。
  - 前端：`npm run test:game-lab-flow` 15/15（新增面数还原），`test:game-lab-skeleton` 3/3，
    `test:game-lab-viewer-slots` 4/4（新增），`test:i18n-locales` 8/8，`tsc --noEmit` 通过，
    `npm run build` 通过。

## 遗留与限制

- 动画重定向一次只套一个动画，每个动画是一份独立的模型文件；需要一个文件多段动画时，
  可以后续让卡片支持 `animations`（最多 5 个）。
- 骨骼检查卡片不产出素材，「生成实验室流程图」不会还原它（与之前一致）；sg_game 画布上的
  8 张骨骼检查卡片是按真实检查结果补放的。
- 缩略图里的动画需要鼠标悬停才播放；全部同时播放会超过浏览器的 WebGL 上下文上限。
- Sotong Spirit（乌贼）和 Broke Ghost（幽灵）按骨骼检查的推荐用了 biped 骨架，人形动画在
  触手、幽灵尾巴上的效果需要用户在实验室里看一下；不满意可以改用 octopod 等骨架重新绑定。
