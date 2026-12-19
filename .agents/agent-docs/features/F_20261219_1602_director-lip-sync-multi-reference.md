---
author: alexbhyeo
author_email: alexbhyeo@users.noreply.github.com
id: F_20261219_1602_director-lip-sync-multi-reference
title: 导演模式「图音生视频」支持 MiniMax 对口型与多张参考图
type: F
created: 2026-12-19 16:02
updated: 2026-12-19
designs: []
design_note: 制作歌曲 MV 时发现的能力缺口，无独立设计文档。
modules:
  - agent-server
  - web-ui
files:
  - jiuwenswarm/agents/harness/common/tools/gen_toolkits.py
  - jiuwenswarm/server/runtime/director/director_manager.py
  - jiuwenswarm/channels/web/frontend/src/features/director/lab/LabCanvas.tsx
  - jiuwenswarm/channels/web/frontend/src/features/director/lab/labTypes.ts
  - jiuwenswarm/channels/web/frontend/src/features/director/lab/nodes/ProcessNode.tsx
  - tests/unit_tests/agents/test_gen_toolkits.py
  - tests/unit_tests/server/runtime/test_director_image_audio2video_mode.py
---

# 导演模式「图音生视频」对口型与多参考图

## 关联依据

- 用户需求（2026-12-19）：在导演模式实验室中制作整首歌曲 MV，演唱镜头需要对口型，且主角长相保持一致。
- 卡片契约见 `features/director/ARCHITECTURE.md` 的处理卡片表（`imageAudio2video`）。

## 实际实现与开发决策

- **MiniMax 发送参考音频**：原代码认为 MiniMax-H3 不支持参考音频并直接报错，实际支持。现在以 `reference_audio` 内联发送，不需要公网链接。
- **有音频时首帧改作参考图**：参考音频只存在于参考生视频，与首帧互斥，因此首帧并入参考图并排在最前。尾帧与参考图或音频同时出现时明确报错。
- **显式发送 `generate_audio`**：服务商默认生成声音，不发送该字段时“无声音”不生效。
- **图音生视频最多接 9 张参考图**：脸部、服装、场景一起参考，人物更稳定。第一张仍走 `reference_image_path`，其余走 `reference_image_paths`，单张图的请求形态不变。素材 `params` 同时记录两者。

## 实际执行与证据

| 日期 / 范围 | 环境 | 入口 | 结果 | 未覆盖 |
| --- | --- | --- | --- | --- |
| 2026-12-19 单元测试 | 模拟服务商响应 | `test_gen_toolkits.py` 与 `server/runtime` 中的导演模式用例 | 398 项通过 | 真实模型 |
| 2026-12-19 前端 | 本机 | TypeScript 检查、前端构建、导演模式前端测试 | 通过 | 多图连线没有专门的前端用例 |
| 2026-12-19 真实 MiniMax-H3 | 本机真实服务 | 以 RPC 生成一首歌的 42 个镜头，其中 29 个对口型 | 全部生成，口型基本吻合 | 逐字完全准确的口型；其他服务商的多图加音频 |

## 已知遗留

- 同一项目被并发保存时，后写入的一方可能覆盖前一方新增的素材（上传与生成同时进行时遇到过一次），本次未修复。
- 口型并非每个字都准确；参考图靠前的是脸部照片时，人物一致性更好。
