import assert from 'node:assert/strict';
import test from 'node:test';
import {
  AUDIO_STYLE_CUSTOM_MAX,
  AUDIO_STYLE_OPTIONS,
  audioStyleLabelKey,
  isCustomAudioStyle,
} from '../node_modules/.cache/director-audio-style/audioStyles.js';

test('presets, including the empty default, are not custom', () => {
  for (const o of AUDIO_STYLE_OPTIONS) assert.equal(isCustomAudioStyle(o.instruction), false);
});

test('free-text voice briefs are custom and use the custom label', () => {
  const brief = 'A native Singaporean man in his early 30s with an authentic Singlish accent.';
  assert.equal(isCustomAudioStyle(brief), true);
  assert.equal(audioStyleLabelKey(brief), 'director.audioStyle.custom');
});

test('the custom limit fits a several-sentence voice brief', () => {
  assert.ok(AUDIO_STYLE_CUSTOM_MAX >= 600);
});
