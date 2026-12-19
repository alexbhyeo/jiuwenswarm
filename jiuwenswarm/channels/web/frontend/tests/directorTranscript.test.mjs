import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import {
  formatLineTime,
  parseTranscript,
  transcribeErrorKey,
  transcriptToSrt,
} from '../node_modules/.cache/director-transcript/transcript.js';
import { PROCESS_KIND_MAX_AUDIOS, PROCESS_KIND_MODE, defaultGenerateAudio } from '../node_modules/.cache/director-transcript/labTypes.js';

const read = (path) => readFileSync(new URL(path, import.meta.url), 'utf8');

test('line times round to tenths and carry into minutes', () => {
  assert.equal(formatLineTime(0), '00:00.0');
  assert.equal(formatLineTime(65.34), '01:05.3');
  assert.equal(formatLineTime(59.96), '01:00.0');
});

test('SRT has one numbered cue per line with exact times', () => {
  const srt = transcriptToSrt(
    parseTranscript({ lines: [{ start: 0.4, end: 2.1, text: '你好' }, { start: 3661.2345, end: 3662, text: 'bye' }] }),
  );
  assert.equal(srt, '1\n00:00:00,400 --> 00:00:02,100\n你好\n\n2\n01:01:01,235 --> 01:01:02,000\nbye\n');
});

test('anything that is not a transcript is rejected', () => {
  for (const raw of [null, 'x', {}, { lines: 'x' }]) assert.equal(parseTranscript(raw), null);
});

test('only an explicit flag marks a transcript as corrected', () => {
  assert.equal(parseTranscript({ lines: [] }).corrected, false);
  assert.equal(parseTranscript({ lines: [], corrected: true }).corrected, true);
});

test('the card takes one audio input and produces a transcript', () => {
  assert.equal(PROCESS_KIND_MODE.audio2transcript, 'transcript');
  assert.equal(PROCESS_KIND_MAX_AUDIOS.audio2transcript, 1);
  assert.equal(defaultGenerateAudio('audio2transcript'), false);
  assert.equal(defaultGenerateAudio('imageAudio2video'), true);
});

test('every server error code has text in both languages', () => {
  const server = read('../../../../server/runtime/director/director_transcribe.py') +
    read('../../../../server/runtime/director/director_manager.py') +
    read('../../../../server/runtime/director/director_lyrics.py');
  const codes = [...new Set([...server.matchAll(/"(TRANSCRIBE_(?:NO|BAD|TOO|AUTH|FAILED|LYRICS)\w*)"/g)].map((m) => m[1]))];
  assert.ok(codes.length >= 10, codes.join());
  for (const lang of ['zh', 'en']) {
    const texts = JSON.parse(read(`../src/i18n/locales/${lang}.json`)).director.lab;
    assert.ok(texts.process.audio2transcript);
    for (const code of codes) {
      assert.equal(transcribeErrorKey(code), `director.lab.transcribeError.${code}`);
      assert.ok(texts.transcribeError[code], `${lang} ${code}`);
    }
  }
  assert.equal(transcribeErrorKey('GENERATION_FAILED'), null);
});
