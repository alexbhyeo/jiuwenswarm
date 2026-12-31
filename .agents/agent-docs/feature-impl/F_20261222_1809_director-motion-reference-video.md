---
author: alexbhyeo
author_email: alexbhyeo@users.noreply.github.com
id: F_20261222_1809_director-motion-reference-video
title: 导演模式「动作参考生视频」与「视频剪裁」处理卡片
type: F
created: 2026-12-22 18:09
updated: 2026-12-22
designs: []
design_note: 用户直接提出的需求（照编舞视频生成舞蹈短视频），按需新增两张处理卡片，无独立设计文档。
modules:
  - agent-server
  - web-ui
files:
  - jiuwenswarm/agents/harness/common/tools/gen_toolkits.py
  - jiuwenswarm/agents/harness/common/tools/video_gen_tools.py
  - jiuwenswarm/server/runtime/director/director_manager.py
  - jiuwenswarm/server/runtime/director/director_video_trim.py
  - jiuwenswarm/channels/web/frontend/src/features/director/types.ts
  - jiuwenswarm/channels/web/frontend/src/features/director/directorApi.ts
  - jiuwenswarm/channels/web/frontend/src/features/director/lab/labTypes.ts
  - jiuwenswarm/channels/web/frontend/src/features/director/lab/LabCanvas.tsx
  - jiuwenswarm/channels/web/frontend/src/features/director/lab/nodes/ProcessNode.tsx
  - jiuwenswarm/channels/web/frontend/src/features/director/styles/director.css
  - jiuwenswarm/channels/web/frontend/src/features/director/ARCHITECTURE.md
  - jiuwenswarm/channels/web/frontend/tests/directorMotionTrim.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/directorCardDetailVisibility.test.mjs
  - tests/unit_tests/server/runtime/test_director_motion_and_trim_modes.py
---

# 导演模式「动作参考生视频」与「视频剪裁」实施与决策归档

## 关联依据

- 用户需求（2026-12-22）：cny_song 项目用 MiniMax-H3 做 30–50 秒竖屏舞蹈短视频，主角按 `dance_movements.mp4` 的编舞跳舞；MiniMax-H3 可以接视频、图片和音频参考；需要时新增处理卡片，步骤都要摆在实验室画布上供核对。
- 接口依据：MiniMax-H3 `POST /v2/video_generation` 的 `content` 数组，视频参考为 `{"type": "video_url", "video_url": {"url": ...}, "role": "reference_video"}`（第三方文档说明，已用真实接口验证，见下）。
- 卡片契约见 `features/director/ARCHITECTURE.md` 的处理卡片表（`motionRef2video`、`videoTrim`）。

## 实际实现与开发决策

- **新卡片而不是扩展「图音生视频」**：图音生视频必须有参考音频，语义是对口型；动作参考的核心输入是一段视频，音频可选。合成一张卡片会让两种用法的必填项互相冲突，所以新增 `motionRef2video`，复用多参考图端口、视频端口和音频端口。
- **本地片段直接内嵌**：已有的「视频生视频」只接受 HTTPS 链接，本机又没有配置对象存储。实测 MiniMax-H3 接受 `data:video/mp4;base64,…` 形式的参考视频，所以新增 `generate_video(reference_video_paths=...)`：本地文件转成 data URI（上限 20 MB），HTTPS 链接原样传。原来的 `reference_video_path`（OpenRouter 视频生视频）不变。
- **只在 MiniMax 上开放**：`gen_toolkits.submit_video` 对其他后端返回明确错误，避免静默丢掉参考视频后生成一段无关的片段。参考视频与首尾帧不能混用；带参考视频时首帧改作参考图，与参考音频的处理一致。
- **参考片段先剪**：编舞视频长 3 分 24 秒，画面里还有标题、动作名、计数和另一个骨架视角，模型会照抄这些。服务商要求参考视频 2–15 秒，所以新增本地的 `videoTrim`（ffmpeg 剪时间段 + 按像素裁切，默认去声），每个镜头剪出与歌曲同一时间段的几秒。不调用模型，不计费。
- **计费提示**：真实调用的 `usage` 显示参考视频的秒数按输入计费（4 秒片段计 8 秒），卡片提示和 MV 脚本的预算都按两倍估算。
- **服务端校验**：提示词、至少一张参考图、就绪的参考视频必填；参考视频时长用 `probe_media` 检查 2–15 秒；连了音频但未就绪时报错。全部在调用服务商之前完成。
- `song-mv-producer` 技能（用户工作区，不在仓库内）新增 `motion` 步骤和 `motion_video` 计划字段，并为每个短视频指定独立的卡片前缀（`--prefix`），避免第二个短视频覆盖第一个的卡片。

## 实际执行与证据

| 日期 / 范围 | 环境 | 入口 | 结果 | 未覆盖 |
| --- | --- | --- | --- | --- |
| 2026-12-22 单元测试 | 模拟服务商响应；剪裁用真实 ffmpeg | `test_gen_toolkits.py`、`test_video_gen_tools.py` 与全部导演模式用例 | 248 + 282 项通过 | 真实服务 |
| 2026-12-22 前端 | 本机 | TypeScript 检查、构建、全部 11 组 `test:director-*`（`directorCardDetailVisibility` 的源码匹配按新卡片放宽）与 `test:i18n-locales` | 通过 | — |
| 2026-12-22 浏览器 | 本机真实服务，cny_song 项目 | 打开实验室 | 9 张「视频剪裁」与 9 张「动作参考生视频」卡片、41 张卡片 90 条连线全部显示，标签正确，无页面错误；剪裁卡片不显示文字提示行 | 卡片截图（无头浏览器无法缩放到该区域） |
| 2026-12-22 真实 MiniMax | 直接调用接口 | 2 张人物图 + 4 秒内嵌参考视频，768P 9:16 | 成功，人物跟随参考动作；`usage.input_seconds` 为 4 | — |
| 2026-12-22 真实服务 | 本机，cny_song 项目 | `mv.py motion`、`frames`、`videos`（经 `director.generate`） | 9 段参考片段剪裁成功（640×590、无声）；9 段成片动作跟随参考、脸和服装一致；40 秒 1080×1920 成片无黑场或定格 | 在浏览器卡片上手动点击生成；视频理解自动检查（OpenRouter 密钥返回 401） |

## 已知遗留

- 只有 MiniMax 后端支持参考视频；换成其他视频服务商时卡片会报错。
- 参考视频时长检查依赖 ffmpeg 能读出时长，读不出时放行，由服务商校验。
- 剪裁的裁切框按像素填写，没有可视化框选。
