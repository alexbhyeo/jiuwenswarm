---
id: F_20261228_0012_game-lab-staff-walk
title: 游戏工坊实验室——持杖行走卡片与 staff-walk-rigging 技能
type: F
author: alexbhyeo
author_email: alexbhyeo@users.noreply.github.com
created: 2026-12-28 00:12
updated: 2026-12-28 00:12
designs:
  - D-20261116-1047-game-workshop-lab
modules:
  - jiuwenswarm/server/runtime/game
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/server/runtime/director
  - jiuwenswarm/common/schema
  - jiuwenswarm/channels/web/frontend/src/features/game
  - jiuwenswarm/resources/agent/workspace/skills
files:
  - jiuwenswarm/server/runtime/game/blender_scripts/staff_walk.py
  - jiuwenswarm/server/runtime/game/game_item_blender.py
  - jiuwenswarm/server/runtime/game/game_manager.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/director/gateway_forwarding.py
  - jiuwenswarm/common/schema/message.py
  - jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/staff-walk-rigging/SKILL.md
  - jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/staff-walk-rigging/scripts/staff_walk_job.py
  - jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/staff-walk-rigging/scripts/render_sheet.py
  - jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/SKILL.md
  - jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/catalog.md
  - jiuwenswarm/channels/web/frontend/src/features/game/gameApi.ts
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/GameLabCanvas.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/GameLabActionsContext.tsx
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/labFlow.ts
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/labTypes.ts
  - jiuwenswarm/channels/web/frontend/src/features/game/lab/nodes/GameRefineNodes.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/gameLabFlow.test.mjs
  - tests/unit_tests/server/runtime/test_game_refine.py
  - tests/unit_tests/resources/test_staff_walk_rigging_skill.py
---

# 游戏工坊实验室——持杖行走卡片与 staff-walk-rigging 技能

## 背景

预设行走动作不知道角色手里有杖：sg_game 的「土地守护神」用 Tripo 的 walk 预设后，手臂垂下、手杖横着甩在身侧，
披风因为带着手臂权重被撕扯。先为这一个角色手工写了骨架和行走，用户确认效果后，再做成通用卡片；疑难角色另用技能处理。

## 方案

### 卡片（`staff_walk`，动作菜单，需要 Blender）

`game.assets.staff_walk` 走精修任务框架，Blender 运行固定脚本 `blender_scripts/staff_walk.py`。输入必须是已绑定的双足
角色（Tripo 或 Mixamo/Meshy 骨架）：

1. **读取骨架**：取静止姿势的关节和权重，手指并入手掌；按左右轴把角色转到正面。左右手交叉、朝向不对时拒绝。
2. **找手杖**：不看颜色。对网格做水平切片，在小截面里找一条经过手掌、向下伸到地面附近的直线。底端高于身高 16% 视为
   短道具并拒绝。杖头、矛尖等按连通和轴线并入。
3. **权重**：沿用原骨架的权重，只改错的地方。手杖和握杖的手是一个刚体；手臂权重只留在与前臂连通的表面上，披风拿回躯干。
4. **行走**：杖与另一侧的脚同时落地，占地 62%，着地期间杖尖和脚底相对地面不动；腿和持杖臂用两骨 IK 解到接触点，
   髋部自动降到两腿都够得着。原地循环，两步一个周期。
5. **检查**：在变形后的网格上测打滑、穿地、拉伸、肢体伸长和首尾衔接，超限则报错，不产出模型。

选项：持杖手（自动 / 左 / 右）、节奏（1 / 1.25 / 1.5 秒两步）、步幅（腿长的 0.26 / 0.36 / 0.46）。产出 params 另记
`staff_hand`、`qa` 和 `speed`（每秒移动多少个身高，游戏按它移动角色才不会滑步）。

### 技能（`staff-walk-rigging`，内置能力目录 `workswarm-builtin` 的条目）

面向卡片拒绝或效果不好的角色。智能体先 `inspect`（四视图加坐标网格），再 `build`（六个时刻、四个方向的检视图），
逐轮修正。骨架和行走仍由同一个脚本生成，技能只多传 `fixes`：`staff`、`joints`、`weights`、`chains`（披风、尾巴的
独立摆动骨骼）。卡片从不发送 `fixes`。规则：不覆盖源文件、脚本成功不等于通过、必须看图、最多 6 轮、付费重做先问用户。

## 验证（2026-12-28）

- 单测：`test_game_refine.py` 新增 6 项（选项、无 Blender、设置保留、失败不留模型，以及真实 Blender 下侧向小人持杖行走与
  空手拒绝）；技能测试 4 项（文件齐全、目录登记与数量、文档限值与脚本一致、不覆盖源文件）；游戏相关后端单测 159 项通过。
- 前端：`tsc` 通过，`test:game-lab-flow` 23 项、`test:i18n-locales` 通过。
- 真实角色：

  | 角色 | 骨架 | 结果 |
  |---|---|---|
  | 土地守护神 | Tripo | 右手持杖；杖滑 0.04%、脚滑 0.07% 身高，最大拉伸 1.84（手工版 1.99） |
  | Badang 加一支长矛 | Meshy | 左手持杖；杖滑 0、脚滑 0.19%，拉伸 2.02 |
  | Builder Buddy、Rain Fairy | Tripo | 拒绝：道具太短 |
  | Hang Jebat、Hang Tuah | Meshy | 拒绝：没有找到手杖 |

- 界面：临时项目里点击卡片，土地守护神成功、Builder Buddy 显示失败原因；项目已删除。
- 技能脚本：对土地守护神执行 inspect 与带尾巴、披风链条的 build，检视图正常，拉伸 2.74。

## 遗留

- 只有土地守护神是真实生成的持杖角色；长矛是在 Blender 里加到 Badang 手上的独立部件，未覆盖更多生成模型。
- 技能的步骤由开发时逐条执行验证，尚未由 JiuwenSwarm 智能体独立跑完一遍。
- 卡片不为披风、尾巴加摆动（只保证不撕扯），要摆动用技能的 `chains`。
- 四足、无腿角色和过短的道具不支持。
