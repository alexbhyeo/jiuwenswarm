/**
 * Limits how many WebGL contexts the lab's model thumbnails hold at once.
 *
 * Chrome keeps only about 16 live WebGL contexts per page and silently drops
 * the oldest beyond that, leaving those thumbnails blank. One character in the
 * lab already has a rigged model plus several animation results, so eight
 * characters put 40 skeleton viewers on the canvas. Thumbnails therefore take
 * a slot, render one still frame, keep it as an image and give the slot back;
 * only a handful render at the same moment.
 *
 * Pure (no React, no three.js) so it can be unit tested, see
 * tests/gameLabViewerSlots.test.mjs.
 */

export type SlotLimiter = {
  /** Resolves with a release function once a slot is free. Calling release
   *  more than once is harmless. */
  acquire: () => Promise<() => void>;
  active: () => number;
  waiting: () => number;
};

export function createSlotLimiter(max: number): SlotLimiter {
  const limit = Math.max(1, Math.floor(max));
  let active = 0;
  const queue: Array<() => void> = [];

  const acquire = () =>
    new Promise<() => void>((resolve) => {
      const grant = () => {
        active += 1;
        let released = false;
        resolve(() => {
          if (released) return;
          released = true;
          active -= 1;
          const next = queue.shift();
          if (next) next();
        });
      };
      if (active < limit) grant();
      else queue.push(grant);
    });

  return { acquire, active: () => active, waiting: () => queue.length };
}

/** A rendered still of one model, reused when its card mounts again. */
export type ViewerSnapshot = {
  url: string;
  bones: number;
  animated: boolean;
};

/** Small insertion-ordered cache; the oldest entry goes once it is full. */
export function createSnapshotCache(capacity: number) {
  const entries = new Map<string, ViewerSnapshot>();
  return {
    get: (key: string) => entries.get(key),
    set: (key: string, value: ViewerSnapshot) => {
      entries.delete(key);
      entries.set(key, value);
      while (entries.size > Math.max(1, capacity)) {
        const oldest = entries.keys().next().value;
        if (oldest === undefined) break;
        entries.delete(oldest);
      }
    },
    size: () => entries.size,
  };
}
