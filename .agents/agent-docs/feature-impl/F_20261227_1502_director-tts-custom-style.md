---
id: F_20261227_1502_director-tts-custom-style
title: 导演模式实验室——文生音频卡片支持自定义风格
type: F
author: alexbhyeo
author_email: alexbhyeo@users.noreply.github.com
created: 2026-12-27 15:02
updated: 2026-12-27 15:02
designs: []
design_note: 局部 UI 增强，复用已有的 style 请求字段，无独立设计文档。
modules:
  - jiuwenswarm/channels/web/frontend/src/features/director
files:
  - jiuwenswarm/channels/web/frontend/src/features/director/audioStyles.ts
  - jiuwenswarm/channels/web/frontend/src/features/director/lab/nodes/ProcessNode.tsx
  - jiuwenswarm/channels/web/frontend/src/features/director/styles/director.css
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/directorAudioStyle.test.mjs
  - jiuwenswarm/channels/web/frontend/package.json
---

# 导演模式实验室——文生音频卡片支持自定义风格

## 背景

文生音频卡片的「风格」只有 12 个固定预设（温暖亲切、热情洋溢……）。要做地道的新加坡英语（Singlish）
口播，需要给模型一段完整的声音描述（口音、年龄、性格、常用语气词），预设覆盖不了。

后端早已支持任意风格：`director.generate`（mode=audio）把 `style` 原样作为 OpenRouter `/audio/speech`
的 `instructions` 发出（Gemini TTS 映射为 `speech_metadata.style`），空串不发。缺的只是卡片上的输入入口。

## 方案

- `audioStyles.ts`：新增 `isCustomAudioStyle(style)`（不在预设里即为自定义）与 `AUDIO_STYLE_CUSTOM_MAX = 1200`。
  `audioStyleLabelKey` 本来就会把非预设值映射到 `director.audioStyle.custom`。
- 实验室文生音频卡片（`ProcessNode.tsx`）的风格区在预设后加一个「自定义」按钮；选中后出现多行输入框，
  内容直接写进卡片的 `style`。点任一预设即退出自定义。已保存的自定义风格重开卡片时自动回到自定义状态，
  画布重建（按素材 `params.style` 还原）同样保留原文。
- i18n：新增 `director.audioStyle.customPlaceholder`（zh/en），示例即一段 Singlish 声音描述。
- 创意页的风格下拉仍只有预设，本次未改。

## 验证（2026-12-27）

- `npx tsc --noEmit` 通过；`npm run test:director-audio-style`（新增 3 项）、`test:director-lab-audio`、
  `test:i18n-locales` 通过。
- 真实生成：项目 sg_conversation 用两张卡片朗读 "Walao eh! You cannot like that leh."，模型
  `google/gemini-3.8-flash-tts`，音色 Puck / Algenib 各配一段自定义 Singlish 描述。产物 3.4 s / 2.6 s，
  只读出正文、没有把风格描述念出来。转写模型（cohere/transcribe-2）对 Singlish 识别不准
  （"walao eh" 转成 "Wallawe" / "Wallahi"），口音与语气词需人工试听确认。

## 遗留

- 创意页（ComposerCard）的风格下拉没有自定义入口。
