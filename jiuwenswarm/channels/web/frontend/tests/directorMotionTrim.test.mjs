import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import {
  DEFAULT_TRIM_SECONDS,
  PROCESS_KIND_MAX_AUDIOS,
  PROCESS_KIND_MAX_IMAGES,
  PROCESS_KIND_MAX_VIDEOS,
  PROCESS_KIND_MODE,
  PROCESS_KIND_MULTI_REF,
  audioInputOptional,
  defaultGenerateAudio,
} from '../node_modules/.cache/director-motion-trim/labTypes.js';

const read = (path) => readFileSync(new URL(path, import.meta.url), 'utf8');

test('动作参考生视频 takes stills, one motion clip and an optional song, and makes a silent video', () => {
  assert.equal(PROCESS_KIND_MODE.motionRef2video, 'video');
  assert.equal(PROCESS_KIND_MAX_IMAGES.motionRef2video, 1);
  assert.equal(PROCESS_KIND_MULTI_REF.motionRef2video, true);
  assert.equal(PROCESS_KIND_MAX_VIDEOS.motionRef2video, 1);
  assert.equal(PROCESS_KIND_MAX_AUDIOS.motionRef2video, 1);
  assert.equal(audioInputOptional('motionRef2video'), true);
  assert.equal(audioInputOptional('imageAudio2video'), false);
  assert.equal(defaultGenerateAudio('motionRef2video'), false);
});

test('视频剪裁 takes one video and drops its sound by default', () => {
  assert.equal(PROCESS_KIND_MODE.videoTrim, 'video');
  assert.equal(PROCESS_KIND_MAX_VIDEOS.videoTrim, 1);
  assert.equal(PROCESS_KIND_MAX_IMAGES.videoTrim, 0);
  assert.equal(PROCESS_KIND_MAX_AUDIOS.videoTrim, 0);
  assert.equal(defaultGenerateAudio('videoTrim'), false);
  assert.ok(DEFAULT_TRIM_SECONDS > 0);
});

test('both cards are in the video menu and reach their server modes', () => {
  const canvas = read('../src/features/director/lab/LabCanvas.tsx');
  const menu = canvas.slice(canvas.indexOf('const VIDEO_PROCESS_KINDS'), canvas.indexOf('const AUDIO_PROCESS_KINDS'));
  assert.match(menu, /'motionRef2video'/);
  assert.match(menu, /'videoTrim'/);
  assert.match(canvas, /data\.kind === 'motionRef2video'\s*\?\s*'motion_ref2video'/);
  assert.match(canvas, /data\.kind === 'videoTrim'\s*\?\s*'video_trim'/);
  const server = read('../../../../server/runtime/director/director_manager.py');
  assert.match(server, /_MODE_MOTION_REF2VIDEO = "motion_ref2video"/);
  assert.match(server, /_MODE_VIDEO_TRIM = "video_trim"/);
  const api = read('../src/features/director/directorApi.ts');
  for (const field of ['trim_start', 'trim_end', 'crop', 'keep_audio']) assert.match(api, new RegExp(`${field}:`));
});

test('the cards have their text in both languages', () => {
  for (const lang of ['zh', 'en']) {
    const lab = JSON.parse(read(`../src/i18n/locales/${lang}.json`)).director.lab;
    for (const kind of ['motionRef2video', 'videoTrim']) assert.ok(lab.process[kind], `${lang} ${kind}`);
    for (const key of [
      'motionVideo', 'lipSyncAudio', 'motionHint', 'trimRange', 'trimStart', 'trimEnd', 'trimCrop',
      'trimCropPlaceholder', 'trimKeepAudio', 'trimKeepAudioHint', 'trimHint', 'trimRangeInvalid',
    ]) {
      assert.ok(lab[key], `${lang} ${key}`);
    }
  }
});

test('the trim card has no prompt row', () => {
  const node = read('../src/features/director/lab/nodes/ProcessNode.tsx');
  assert.match(node, /\{!isUpscale && !isTrim && \(/);
});
