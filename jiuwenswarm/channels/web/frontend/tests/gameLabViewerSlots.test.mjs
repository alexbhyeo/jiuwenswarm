// The lab's model thumbnails share a few WebGL slots (viewerSlots.ts):
// Chrome drops the oldest WebGL contexts beyond about 16 per page, and a lab
// with eight rigged characters has 40 skeleton thumbnails. These pin that
// 1. no more than `max` holders run at once, the rest wait in order;
// 2. releasing twice frees only one slot;
// 3. the still cache keeps the newest entries and refreshes a re-set key.

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { createSlotLimiter, createSnapshotCache } from '../node_modules/.cache/game-lab-viewer-slots/viewerSlots.js';

const flush = () => new Promise((resolve) => setImmediate(resolve));

test('at most max holders at once; waiters get slots in order', async () => {
  const slots = createSlotLimiter(2);
  const order = [];
  const releases = [];
  for (const name of ['a', 'b', 'c', 'd']) {
    void slots.acquire().then((release) => {
      order.push(name);
      releases.push(release);
    });
  }
  await flush();
  assert.deepEqual(order, ['a', 'b']);
  assert.equal(slots.active(), 2);
  assert.equal(slots.waiting(), 2);

  releases[0]();
  await flush();
  assert.deepEqual(order, ['a', 'b', 'c']);
  assert.equal(slots.active(), 2);

  releases[1]();
  releases[2]();
  await flush();
  assert.deepEqual(order, ['a', 'b', 'c', 'd']);
  assert.equal(slots.active(), 1);
  assert.equal(slots.waiting(), 0);
});

test('releasing the same slot twice frees it once', async () => {
  const slots = createSlotLimiter(1);
  const first = await slots.acquire();
  let secondGranted = false;
  let thirdGranted = false;
  void slots.acquire().then(() => {
    secondGranted = true;
  });
  void slots.acquire().then(() => {
    thirdGranted = true;
  });
  first();
  first();
  await flush();
  assert.equal(secondGranted, true);
  assert.equal(thirdGranted, false, 'a repeated release must not hand out an extra slot');
  assert.equal(slots.active(), 1);
});

test('a limit below one still allows one holder', async () => {
  const slots = createSlotLimiter(0);
  await slots.acquire();
  assert.equal(slots.active(), 1);
});

test('the still cache drops its oldest entry and refreshes a re-set key', () => {
  const cache = createSnapshotCache(2);
  const still = (url) => ({ url, bones: 78, animated: false });
  cache.set('a', still('1'));
  cache.set('b', still('2'));
  cache.set('a', still('3'));
  cache.set('c', still('4'));
  assert.equal(cache.size(), 2);
  assert.equal(cache.get('b'), undefined, 'b is the oldest once a is set again');
  assert.equal(cache.get('a').url, '3');
  assert.equal(cache.get('c').url, '4');
});
