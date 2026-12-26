---
id: F_20261225_2235_game-lab-meshy-motion
title: 游戏工坊实验室——Meshy 卡片：生图、图转3D、绑定、动作库、文字/视频转动作
type: F
author: alexbhyeo
author_email: alexbhyeo@users.noreply.github.com
created: 2026-12-25 22:35
updated: 2026-12-26 12:44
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
  - jiuwenswarm/server/runtime/game/game_item_meshy.py
  - jiuwenswarm/server/runtime/game/game_glb.py
  - jiuwenswarm/server/runtime/game/game_manager.py
  - jiuwenswarm/server/runtime/game/game_lab_chat.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/director/gateway_forwarding.py
  - jiuwenswarm/common/schema/message.py
  - jiuwenswarm/common/config_panel/config_set_handlers.py
  - jiuwenswarm/channels/web/frontend/src/features/game/gameApi.ts
  - jiuwenswarm/channels/web/frontend/src/features/game/GameRail.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/GameLabCanvas.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/GameLabActionsContext.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/labFlow.ts
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/labTypes.ts
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/gameLab.css
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/nodes/GameMotionNodes.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/nodes/GameVideoNode.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/nodes/GameMeshyNodes.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/nodes/GameModelPartNode.tsx
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/agent/AgentSettings.tsx
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/agent/definition.ts
  - jiuwenswarm/channels/web/frontend/src/features/settings/services/settingsContract.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/gameLabFlow.test.mjs
  - tests/unit_tests/server/runtime/test_game_assets_motion.py
  - tests/unit_tests/server/runtime/test_game_lab_chat.py
---

# 游戏工坊实验室——Meshy 卡片：生图、图转3D、绑定、动作库、文字/视频转动作

## 背景

用户要求在游戏模式的处理卡片里接入 Meshy（参考
[video-to-motion](https://docs.meshy.ai/en/api/v2/video-to-motion) 文档），新增「文字转动作」
「视频转动作」两张卡片，并跑端到端测试确认结果正确。

读文档和实测后确认：Meshy 的 `text-to-motion`、`video-to-motion` 只产出**动作本身**，
不带角色——文字转动作给 FBX（`prime`）或 BVH（`swift`），视频转动作给一个只有骨架的 GLB。
实验室只能预览 GLB 角色，光拿到一段动作文件用户在实验室里什么也看不到，也没法直接用在游戏里。

## 方案

### 两张卡片都把动作套到连上的角色身上

每张卡片接一个角色 3D 模型，按下面三步得到一个带动画的角色 GLB：

1. `POST /rigging`：把角色 GLB 以 data URI 上传给 Meshy 绑定（Mixamo 骨架）；
2. 同时提交 `POST /text-to-motion`（描述、2–10 秒、`prime`/`swift`）或
   `POST /video-to-motion`（视频 data URI，mp4/mov/avi，≤200 MB）——两者互不依赖，并行跑；
3. 两者都成功后 `POST /animations`（`rig_task_id` + `motion_task_id`），下载
   `animation_glb_url` 作为产出模型素材。

所有任务都通过 `GET /tasks/{id}` 读取状态。

- 后端：新模块 `game_item_meshy.py` 只负责调用 Meshy；`game_manager` 新增
  `game.assets.text_to_motion`、`game.assets.video_to_motion` 和共用的
  `game.assets.motion_check_status`。卡片处于哪一步、各任务 id 记在占位素材的 params 里
  （`stage`: `prepare` → `animate`），轮询以占位素材为准，服务重启后也能接着推进。
- **绑定复用**：绑定成功后把 `meshy_rig`（任务 id + 过期时间）记在角色素材上；同一个角色
  再跑动作卡片时，只要绑定还有 1 小时以上有效期（Meshy 保留 3 天）就直接复用，省一次绑定
  （5 积分、约 20 秒）。
- 提交前校验：描述非空且 ≤400 字符、时长 2–10 秒且为 0.5 的整数倍、模式只能是
  `prime`/`swift`、视频格式与大小、角色必须是 glb 且 ≤100 MB；不合法直接返回
  `INVALID_PARAMS`，不发请求。任一步失败都会删掉占位素材并返回原因。
- 产出素材 `params.source` 为 `text_to_motion` / `video_to_motion`，记下描述/时长/模式或
  视频素材 id、骨架 `mixamo` 和三个 Meshy 任务 id；名称为「… · 文字转动作」「… · 视频转动作」。

### 实验室画布

- 动画菜单新增「文字转动作」「视频转动作」两张卡片。文字转动作卡片有描述、时长（2–10 秒）、
  模式（精细 prime / 快速 swift）；视频转动作卡片有两个输入口（角色模型、视频），并带
  「上传视频」按钮。
- 新增 `video` 节点：素材栏里的视频现在可以拖进画布；在卡片上上传的视频走已有的认证
  `file.upload_chunk`（512 KiB 分块）写进用户目录，再用 `game.assets.import` 登记成视频素材，
  自动在卡片左侧放一个视频节点并连到 `video` 口。
- 产出模型按「带骨骼动画」显示（同动画重定向的产出：静帧 + 悬停播放）。
- 「生成实验室流程图」能还原两张卡片：文字转动作带回描述/时长/模式；视频转动作的视频素材
  连到卡片的 `video` 口。

### 设置页

新增「Meshy 动作」凭据槽（API 地址、API 密钥、开关，对应 `MESHY_API_BASE`、`MESHY_API_KEY`、
`MESHY_ENABLED`）。原来只给 Tripo3D 用的凭据槽组件改成通用的 `CredentialSlotSettings`，
Tripo3D 和 Meshy 各传一份配置，界面和行为不变。

### 实验室助手

新增 `text_to_motion`、`video_to_motion` 两个工具（共 9 个），视频按素材名称引用；
系统提示说明两张卡片不需要先自动绑定、只适用于两条腿的人形角色。

## 取舍

- **不提供只出动作文件的模式。** 文字转动作的 FBX/BVH 实验室无法预览，也不是现有任何卡片的
  输入，单独产出没有用处；需要纯动作文件时可以后续再加。
- **绑定用 Meshy 自己的，不复用 Tripo3D 的绑定。** Meshy 的 `animations` 只接受 Meshy 的
  `rig_task_id`；产出的是 Mixamo 骨架（28 个关节），与 Tripo 骨架（78 个关节）的动画不能混用，
  这一点写进了卡片产出的 `skeleton` 字段。
- **上传复用 `file.upload_chunk`。** 游戏模式原来没有上传入口；这条认证分块上传是设计画布
  已在用的通道，不新增 HTTP 端点。

## 验证

环境：macOS，本地调试服务（`make restart-debug`），Meshy 正式接口（Pro 账号），在 sg_game
项目（`gproj_106e1332`）里用之前做好的 2D 转 3D 模型。

- **先直接调接口验证可行性**：Huat Spirit 的 Tripo 模型绑定 21 秒、文字转动作 48 秒、
  套用 11 秒，产出 GLB 保留原网格（49,554 面）和贴图，28 个关节、3.97 秒动画。
- **真实页面端到端**（Playwright 无头 Chromium，点击、拖线、填写都在界面上完成）：
  - 文字转动作：从动画菜单加卡片，把 Builder Buddy 的 2D 转 3D 模型连到卡片，填
    「开心地挥手打招呼，然后竖起大拇指」、3 秒、prime，点「生成动作」：55 秒成功，画布上出现
    产出节点。产出 GLB：49,792 面、28 个关节、3 张贴图、动画 2.97 秒。
  - 视频转动作：加卡片，连同一个模型，用「上传视频」选一段 6.58 秒的跳舞视频（H.264、
    1344×768、24 fps，用视频生成做的）：上传后自动出现视频节点并连到卡片，点「生成动作」：
    55 秒成功。产出 GLB 动画 6.53 秒，与视频时长一致；绑定任务 id 与文字转动作相同，
    确认复用了绑定。
  - 画布保存了两张卡片、视频节点、产出与连线；重新打开实验室后全部还原。
- **实验室助手**：一句「给 Huat Spirit … 做一个 4 秒的动作：双手抱拳向前作揖拜年」，
  助手调用文字转动作，40 秒完成，产出 3.97 秒动画。
- 「生成实验室流程图」重建后画布 128 个节点、127 条连线，3 张动作卡片和视频节点位置与连线正确；
  页面上 43 个骨骼模型缩略图全部就绪。
- 积分：4 次完整流程共用 90 积分（绑定 5、文字转动作 prime 10、视频转动作每秒 5、套用 3）。
- **自动化测试**：
  - `uv run pytest tests/unit_tests/server/runtime/ -k game`：74 passed（新增
    `test_game_assets_motion.py` 29 个：三段推进、绑定复用与过期、各步失败清理、输入校验、
    请求体与任务状态映射、提交错误；实验室助手新增 4 个）。
  - 前端：`npm run test:game-lab-flow` 17/17（新增 2 个），`test:game-lab-skeleton` 3/3，
    `test:game-lab-viewer-slots` 4/4，`test:i18n-locales` 8/8，`tsc --noEmit` 通过，
    `npm run build` 通过。

## 只用 Meshy 做角色：生图、图转3D、绑定、动作库（2026-12-25）

用户随后新建 `my_game`，要求用海报「Hikayat Melayu」里的 12 个角色做游戏角色，3D 部分只用 Meshy
（生图按用户要求用 OpenRouter，走已有的「图生图」卡片）。游戏模式原有的 2D 转 3D、自动绑定、
动画重定向都是 Tripo3D，所以新增四张 Meshy 卡片：

- **Meshy 生图**（图片菜单）：连了参考图（最多 5 张）走 `image-to-image`，没连走 `text-to-image`
  （可选 A/T 字姿势）；模型 nano-banana-2 / nano-banana / nano-banana-pro / gpt-image-2，产出透明
  背景的角色/世界图片。
- **Meshy 图转3D**（图片菜单）：`image-to-3d`，`ai_model=latest`、重拓扑三角面、默认 3 万面、
  `texture_model=meshy-7` 贴图、默认 **A 字姿势**（直接生成适合绑定的站姿）；产出记下 Meshy 任务 id
  和过期时间。
- **Meshy 绑定**（动画菜单）：两足（Mixamo 骨架）或四足；图转3D 的产出在有效期内直接用
  `input_task_id` 绑定，不再上传文件，否则上传 GLB。绑定结果记在产出和源模型上，之后的动作卡片复用。
- **Meshy 动作库**（动画菜单）：卡片里读取 Meshy 动作库（804 个动作，按分类/名称筛选、GIF 预览），
  最多选 10 个，`POST /animations` 的 `action_ids` 一次套用，产出一个包含所有动作片段的 GLB；
  没绑定过的角色先自动绑定。完成后选择列表收起，只显示已选动作和「改选动作」。

实现上六张 Meshy 卡片（含文字/视频转动作）共用一套：提交时落 pending 占位素材，进度记在占位素材的
params 里（单任务卡片 `stage=task`，动作类卡片 `prepare → animate`），统一由
`game.assets.meshy_check_status` 推进（原 `motion_check_status` 合并进来）；另有
`game.meshy.animation_library` 给动作库卡片读列表。「生成实验室流程图」能还原四张卡片及其设置。
实验室助手空状态提示补全了它能调用的卡片。

## my_game 实际运行（2026-12-25）

- 12 张角色图：「图生图」卡片以海报为参考逐个重画（OpenRouter `google/gemini-3.1-flash-image`），
  全部与海报一致；Sang Sapurba、Si Tanggang 各多返回一张草图，未登记，已删除。
- 每个角色依次跑 Meshy 图转3D（A 字、3 万面、贴图）→ Meshy 绑定 → Meshy 动作库（按角色选 1–2 个
  动作，例如 Hang Tuah：Thrust Slash + Sword Parry；Badang：Show Both Arm Muscles + Carry Heavy
  Object Walk；Naga Tasik Chini 按四足绑定，用 Cat-Walk）。12 个角色全部成功，每个约 107–199 秒。
- 逐个读取 36 个 GLB：图转3D 产出都是 30,000 面带贴图；11 个人形绑定 28 个关节，龙按四足绑定
  42 个关节；12 个动作库产出各含所选动作片段（带名称，如 `Thrust_Slash` 3.0 s、`Sword_Parry`
  1.83 s），0 个异常。
- 画布：48 张卡片（图生图 12、Meshy 图转3D 12、Meshy 绑定 12、Meshy 动作库 12）+ 海报、12 张图、
  36 个模型，共 97 个节点；在真实页面打开 my_game 实验室，模型缩略图与骨骼正常显示，动作库卡片
  显示已选动作并能读出动作库列表。
- Meshy 积分：1,010 → 521，12 个角色共 489（约每个 41：图转3D 30、绑定 5、动作每个 3）。
- 自动化测试：`tests/unit_tests/server/runtime/ -k game` 93 passed（新增 19 个 Meshy 卡片用例：
  生图带参考图、拒绝无效参考、图转3D 后用任务 id 绑定、无任务时上传、动作库复用绑定、动作 id 校验、
  动作库 RPC、请求体与输入校验）；前端 `test:game-lab-flow` 18/18（新增 Meshy 四卡片还原）。

## 动作片段命名（2026-12-26）

Meshy 套用动作返回的 GLB 用内部任务 id 给片段命名（例如 `_01a2b0a0_aa61_…`），在游戏引擎和
动作合并卡片里都很难认。

- 文字转动作、视频转动作卡片新增可选的"动作名称"输入（最多 40 字符，RPC 参数 `clip_name`）。
  留空时自动取名：文字转动作取描述的前 4 个英文词（首字母大写）或中文描述的第一个短句（最多 12 字）；
  视频转动作取视频名。
- `_advance_motion_apply` 下载结果后用 `game_glb.rename_clips` 改写片段名，并把名称记入素材的
  `params.clip_name`。重流程图时卡片会还原这个名称。改名失败只记日志，不让卡片失败。
- 动作库卡片产出的片段名本来就可读（如 `Thrust_Slash`），不改。
- 验证：`test_game_assets_motion.py` 新增用例，覆盖输入名称写进 GLB、超长名称拒绝（不会发出 Meshy 请求）、
  默认名称规则、重名去重；原有两条流程用例补上默认名称断言。
  my_game 中 Hang Tuah 的 silat 动作（`gasset_8f9270ed`）已把片段改名为 `Silat`。

## 遗留与限制

- 两张卡片只支持两条腿的人形角色（Meshy 绑定的限制）；角色需要面向 +Z、T 字或 A 字站姿，
  Tripo 的 2D 转 3D 模型实测满足。
- Meshy 的文件和绑定 3 天后过期；产出模型已下载到项目里，不受影响，过期后再跑会重新绑定。
- 上传的视频存在用户目录的 `game_uploads/` 下，删除视频素材不会删这个文件。
- Meshy 产出（任务文件与绑定）3 天后过期；产出已下载到项目里。动作库预览 GIF 直接引用 Meshy 的地址。
- 文字转动作卡片比较高，「生成实验室流程图」按固定行高摆放时，下一张卡片会盖住它最后一行状态文字。
