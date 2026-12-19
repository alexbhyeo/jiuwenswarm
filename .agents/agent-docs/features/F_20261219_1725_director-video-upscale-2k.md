---
author: alexbhyeo
author_email: alexbhyeo@users.noreply.github.com
id: F_20261219_1725_director-video-upscale-2k
title: 导演模式「视频升级 2K」处理卡片（768P 再生成）
type: F
created: 2026-12-19 17:25
updated: 2026-12-19
designs: []
design_note: 用户直接提出的单卡片需求，无独立设计文档。
modules:
  - agent-server
  - web-ui
files:
  - jiuwenswarm/agents/harness/common/tools/gen_toolkits.py
  - jiuwenswarm/agents/harness/common/tools/video_gen_tools.py
  - jiuwenswarm/server/runtime/director/director_manager.py
  - jiuwenswarm/channels/web/frontend/src/features/director/lab/labTypes.ts
  - jiuwenswarm/channels/web/frontend/src/features/director/lab/upscale.ts
  - jiuwenswarm/channels/web/frontend/src/features/director/lab/LabCanvas.tsx
  - jiuwenswarm/channels/web/frontend/src/features/director/lab/nodes/ProcessNode.tsx
  - tests/unit_tests/server/runtime/test_director_video_upscale_mode.py
---

# 导演模式「视频升级 2K」实施与决策归档

## 关联依据

- 用户需求（2026-12-19）：已生成的 768P 片段升级到 2K；项目没有这个能力时，在处理卡片里补上。
- 接口依据：MiniMax 官方文档「Create Video Regeneration Task」（`POST /v2/video_regeneration`）。
- 卡片契约见 `features/director/ARCHITECTURE.md` 的处理卡片表（`videoUpscale`）。

## 实际实现与开发决策

- **按任务 ID 再生成**，不上传源片：服务商自己保留原任务的提示词和参考素材，结果与原片内容、动作一致。另一种方式（上传源片）要求重新提交完全相同的输入，且源片必须带音轨，本应用的无声片段不满足，因此不采用。
- **任务 ID 取自文件名** `video_<任务 ID>.mp4`：同步完成的素材没有保存 `job_id`，文件名对新旧素材都可靠。上传或剪辑合成的视频没有任务 ID，直接拒绝。
- **付费前拦截**：没有输入、不是生成的片段、已经是 2K、服务商不是 MiniMax，分别返回 `UPSCALE_*` 错误码，前端按码显示中英文文案。
- **卡片只有一个视频输入**，没有提示词和参数；音轨、比例和时长沿用源片。
- 素材 `params` 用 `upscaled: true` 与「视频生视频」区分，重建流程图时还原成正确的卡片。
- 提交与轮询从 `_minimax_submit_video` 抽成共用函数，区域切换、超时后转后台查询等行为与生成视频相同。

## 实际执行与证据

| 日期 / 范围 | 环境 | 入口 | 结果 | 未覆盖 |
| --- | --- | --- | --- | --- |
| 2026-12-19 单元测试 | 模拟服务商响应 | `test_gen_toolkits.py`、`test_video_gen_tools.py` 与导演模式用例 | 512 项通过 | 真实服务 |
| 2026-12-19 前端 | 本机 | TypeScript 检查、构建、全部 `test:director-*` 与 `test:i18n-locales` | 通过 | — |
| 2026-12-19 浏览器 | 本机真实服务 | 菜单添加卡片、空卡片状态、已生成卡片 | 通过 | 在卡片上点击「生成」的真实付费调用 |
| 2026-12-19 真实 MiniMax | 本机真实服务 | RPC 升级 34 段 4–8 秒片段 | 全部由 1344×768 升为 2560×1440，帧数不变，抽帧对比内容与动作一致 | 超过 7 天的源片 |

## 已知遗留

- 服务商只保留 7 天内的任务，更早的片段会由服务商报错；按任务 ID 再生成需要账号已开通该能力。
- 升级不会修正错误内容（如多余的手指），这类片段应先重做。
