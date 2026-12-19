import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import {
  PROCESS_KIND_MAX_AUDIOS,
  PROCESS_KIND_MAX_IMAGES,
  PROCESS_KIND_MAX_VIDEOS,
  PROCESS_KIND_MODE,
  defaultGenerateAudio,
  supportsAudioOutput,
} from '../node_modules/.cache/director-upscale/labTypes.js';
import { upscaleErrorKey } from '../node_modules/.cache/director-upscale/upscale.js';

const read = (path) => readFileSync(new URL(path, import.meta.url), 'utf8');

test('the card takes exactly one clip and produces a video', () => {
  assert.equal(PROCESS_KIND_MODE.videoUpscale, 'video');
  assert.equal(PROCESS_KIND_MAX_VIDEOS.videoUpscale, 1);
  assert.equal(PROCESS_KIND_MAX_IMAGES.videoUpscale, 0);
  assert.equal(PROCESS_KIND_MAX_AUDIOS.videoUpscale, 0);
});

test('the soundtrack is inherited, so the card has no sound option', () => {
  assert.equal(supportsAudioOutput('videoUpscale'), false);
  assert.equal(defaultGenerateAudio('videoUpscale'), false);
});

test('every server error code has text in both languages', () => {
  const server = read('../../../../server/runtime/director/director_manager.py');
  const codes = [...new Set([...server.matchAll(/"(UPSCALE_\w+)"/g)].map((m) => m[1]))];
  assert.equal(codes.length, 4, codes.join());
  for (const lang of ['zh', 'en']) {
    const texts = JSON.parse(read(`../src/i18n/locales/${lang}.json`)).director.lab;
    assert.ok(texts.process.videoUpscale && texts.upscaleHint);
    for (const code of codes) {
      assert.equal(upscaleErrorKey(code), `director.lab.upscaleError.${code}`);
      assert.ok(texts.upscaleError[code], `${lang} ${code}`);
    }
  }
  assert.equal(upscaleErrorKey('GENERATION_FAILED'), null);
});
