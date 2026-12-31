---
id: F_20261219_1120_director-audio-to-lyrics
title: 导演模式「音频转歌词」处理卡片（带时间戳的转写）
type: F
author: alexbhyeo
author_email: alexbhyeo@users.noreply.github.com
created: 2026-12-19 11:20
updated: 2026-12-19
designs: []
design_note: 用户直接提出的单卡片需求，无独立设计文档。
modules:
  - agent-server
  - web-ui
files:
  - jiuwenswarm/server/runtime/director/director_transcribe.py
  - jiuwenswarm/server/runtime/director/director_lyrics.py
  - jiuwenswarm/server/runtime/director/director_manager.py
  - jiuwenswarm/channels/web/frontend/src/features/director/lab/transcript.ts
  - jiuwenswarm/channels/web/frontend/src/features/director/lab/nodes/TranscriptView.tsx
  - jiuwenswarm/channels/web/frontend/src/features/director/lab/nodes/ProcessNode.tsx
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/agent/AgentSettings.tsx
  - tests/unit_tests/server/runtime/test_director_transcribe.py
---

# 导演模式「音频转歌词」实施与决策归档

## 关联依据

- 用户需求（2026-12-19）：新增处理卡片，把音频转成带时间戳的文字稿，供后续生成歌曲 MV；模型用 OpenRouter `cohere/transcribe-2`。
- 卡片契约见 `features/director/ARCHITECTURE.md` 的处理卡片表（`audio2transcript`）。

## 实际实现与开发决策

- **结果存为 JSON 素材**（类型 `transcript`）：`words` 是模型返回的逐词时间，`lines` 是按停顿（0.7 秒）、句末标点、较长分句的逗号和最长 8 秒切出的歌词行。后续 MV 步骤读文件即可，不必重新转写。
- **统一转成 16 kHz 单声道 16 位 FLAC 再上传**：模型只收 FLAC/MP3/OGG/WAV，而素材库允许 m4a/aac/opus 等；无损编码不会引入时间偏移。必须指定 `s16`，否则 MP3 源会被编成 24 位，体积变大。
- **中文/日文需要指定语言再请求一次**：实测不带 `language` 时，模型按空格切分计时，整首中文歌只得到一个“词”和一个时间；带上 `zh` / `ja` 后逐字计时。先自动识别，发现多个汉字或假名共用一个时间时才带语言重发。
- **歌词以 `text` 为准**：逐字列表会漏掉部分字（如“亮挂”“梦”），只用它提供时间；漏掉的字并入前一个词，保证歌词完整。较长的分句在逗号处换行。
- **可选歌词输入（同日追加）**：用户粘贴歌词后，文字和换行以歌词为准，时间取自识别结果。两侧按字/词做带仿射空位的全局对齐，漏唱或漏识别的整段会落成一个空位，不会打散相邻歌词行。听错的一段沿用该处的时间；完全没识别到的行给估算时间并标记 `estimated`；歌词里没写、但确实唱了的较长段落（如重复副歌）保留识别结果；匹配单位不足三成时判定为另一首歌并报错。
- 有歌词时可直接得知语言，中文歌只需请求一次。
- **独立配置槽 `TRANSCRIBE_*`**：与语音生成、音频理解互不影响；设置页与「语音生成」共用 `AudioSlotSettings`。
- **错误用 `TRANSCRIBE_*` 码**，前端按码显示中英文文案。
- 素材栏暂不列出文字稿：当前只有这张卡片产出和展示它。

## 实际执行与证据

| 日期 / 范围 | 环境 | 入口 | 结果 | 未覆盖 |
| --- | --- | --- | --- | --- |
| 2026-12-19 单元测试 | 模拟服务商响应，真实 ffmpeg | `test_director_transcribe.py`、`npm run test:director-transcript` | 通过 | 真实模型 |
| 2026-12-19 浏览器端到端 | 本机真实服务 + 本地模拟转写接口 | 设置、上传、连线、生成、下载、刷新 | 通过 | 真实模型 |
| 2026-12-19 真实 `cohere/transcribe-2` | 用户提供的密钥；本机合成语音加合成伴奏，行起点已知 | `transcribe_audio` 直接调用 | 8 行中文全部完整，行起点误差约 0.1 秒；英文、中英混合可用；250 秒音频用时约 10 秒 | 真人演唱的歌曲 |
| 2026-12-19 浏览器端到端（真实模型） | 本机真实服务 | 设置、上传、连线、生成、下载、刷新 | 通过 | 真人演唱的歌曲 |
| 2026-12-19 歌词校正 | 真实 `cohere/transcribe-2` + 合成语音 | `transcribe_audio` 与浏览器端到端 | 错字、换行、漏句、繁体歌词均按歌词校正；另一首歌被拒绝；800 字对齐约 0.2 秒 | 真人演唱的歌曲 |

## 已知遗留

- 只用合成语音验证过，真人演唱（拖音、和声、强伴奏）的识别质量和换行效果待用真实歌曲确认。
- 音频约超过 13 分钟可能触及 25 MB 上限；OpenRouter 说明上游单次处理超过 60 秒会超时。
