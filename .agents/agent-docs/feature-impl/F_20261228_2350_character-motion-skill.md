---
id: F_20261228_2350_character-motion-skill
title: 内置技能 character-motion——为任意双足 3D 角色编写动作与双人动作
type: F
author: alexbhyeo
author_email: alexbhyeo@users.noreply.github.com
created: 2026-12-28 23:50
updated: 2026-12-28 23:50
designs:
  - D-20261116-1047-game-workshop-lab
modules:
  - jiuwenswarm/resources/agent/workspace/skills
files:
  - jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/SKILL.md
  - jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/catalog.md
  - jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/character-motion/SKILL.md
  - jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/character-motion/scripts/build_motion.py
  - jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/character-motion/scripts/motion_job.py
  - jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/character-motion/scripts/pair_motions.py
  - jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/character-motion/scripts/render_motion.py
  - jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/character-motion/examples/
  - tests/unit_tests/resources/test_character_motion_skill.py
---

# 内置技能 character-motion

## 背景

实验室的「文字转动作」对舞蹈、武术等动作经常不准确：脚底打滑、姿势认不出、长裙被两腿撕扯。此前为单个角色手写过查宾舞，
效果得到用户认可，本次把做法整理成通用技能，让任何双足角色都能执行一份书面动作。

## 方案

- **动作文件**：JSON，按节拍写姿势（`poses`/`keys`）与步伐（`steps`）。长度以腿长、臂长为单位，手的高度以髋、肩、头顶为刻度，
  因此同一份文件适用于不同体型。
- **执行**（`build_motion.py`，Blender 内运行）：复用持杖行走脚本读取骨架与清理权重；步伐先在地面上规划，落地后的脚完全不动，
  身体跟随双脚，手脚用两段式求解到位；手自动避开衣服。
- **长裙**：检测到包住双腿的裙摆时，去掉封住脚踝的底面，生成 14 列 × 3 段骨骼，用带阻尼的摆动模拟，由双腿推开；裙摆抬起幅度受腿的摆幅限制。
- **双人**（`pair_motions.py`）：两段等长动作合并为一个骨架、一个片段（搭档骨骼加 `Partner_` 前缀），现有查看器与片段编辑无需改动；
  逐段检查两人是否互相穿过。
- **检查**：脚滑、入地、拉伸、步幅、循环接缝、腿穿裙均为实测，超限以退出码 1 报告，文件保留以便查看。

## 取舍

- 不新增画布卡片：动作需要查资料、看图、反复修改，更适合由智能体按技能执行。
- 拉伸上限取 4.2：实测看起来正常的动作最高 3.8，肉眼可见的撕裂从约 5 开始。
- 「腿穿裙」改为只统计露在裙子外侧的点；原先的面相交统计会把裙内的腿误报。

## 验证

- 单元测试 `tests/unit_tests/resources/test_character_motion_skill.py`：文档与脚本的限值一致、示例有效、错误输入有明确提示、不覆盖源文件。
- 实际模型：

| 角色 | 动作 | 结果 |
|---|---|---|
| Bawang Putih、Bawang Merah | 查宾舞 | 无问题项 |
| Hang Tuah、Badang | 出拳踢腿 | 无问题项 |
| 工人、男孩、Huat | 行走 | 无问题项 |
| Hang Tuah 与 Bawang Putih | Joget 双人舞 | 无问题项 |
| 水獭 | 挥手 | 报告拉伸 5.02（右前臂；检视图上看不出异常，原因未查明） |
| Mahsuri | 查宾舞 | 报告撕裂：长发与袖子是同一块表面 |
| Puteri | 查宾舞 | 报告撕裂与入地：拖地长袍 |

- `test_builtin_catalog.py::test_force_install_preserves_builtin_catalog` 在未改动的提交 7f5b143be 上同样失败，与本次无关。

## 遗留

- 手指没有骨骼，不能握拳或拿手帕。
- 粘连的模型与拖地长袍需要先重建模型。
- 舞蹈动作依据公开文字资料编写，次序、节拍分配与手臂路线属于演绎，需要用户观看确认。
