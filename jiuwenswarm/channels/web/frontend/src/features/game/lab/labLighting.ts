/**
 * Lab-wide "model lighting" switch for 3D previews (thumbnails and the
 * enlarged viewer).
 *
 * Generated models only carry a colour texture, so under model-viewer's
 * default even lighting they look flat. With lighting on, previews get a
 * directional environment, a soft ground shadow and a little more exposure;
 * off gives the plain, even look (useful for checking texture colours).
 * The choice is a viewing preference only: model files are not changed.
 * It is kept in localStorage and shared by every viewer on the page.
 */
import { useSyncExternalStore } from 'react';

const STORAGE_KEY = 'jiuwen.gameLab.modelLighting';

const listeners = new Set<() => void>();

function read(): boolean {
  try {
    return window.localStorage.getItem(STORAGE_KEY) !== 'off';
  } catch {
    return true;
  }
}

let current = typeof window === 'undefined' ? true : read();

export function setLabLighting(on: boolean): void {
  current = on;
  try {
    window.localStorage.setItem(STORAGE_KEY, on ? 'on' : 'off');
  } catch {
    // Private mode or storage disabled: keep the choice for this page only.
  }
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** Current switch state plus a setter; re-renders every viewer on change. */
export function useLabLighting(): [boolean, (on: boolean) => void] {
  const on = useSyncExternalStore(subscribe, () => current, () => true);
  return [on, setLabLighting];
}

// Studio light environment, drawn once on a canvas (equirectangular, so x is
// the direction around the model and y the height). model-viewer's built-in
// environments are almost even, which is what makes texture-only models look
// flat; a bright key light and a weaker fill give them visible shading.
const ENV_WIDTH = 512;
const ENV_HEIGHT = 256;
let studioEnvironment: string | null = null;

/** Paint a soft light blob at a direction (yaw/pitch in degrees). */
function paintLight(ctx: CanvasRenderingContext2D, yaw: number, pitch: number, radius: number, color: string): void {
  // In model-viewer's equirectangular mapping the camera side sits at the image edge.
  const x = (((yaw / 360) % 1) + 1) % 1 * ENV_WIDTH;
  const y = (0.5 - pitch / 180) * ENV_HEIGHT;
  const gradient = ctx.createRadialGradient(x, y, 0, x, y, radius);
  gradient.addColorStop(0, color);
  gradient.addColorStop(1, 'rgba(0, 0, 0, 0)');
  ctx.fillStyle = gradient;
  ctx.fillRect(x - radius, y - radius, radius * 2, radius * 2);
}

function studioEnvironmentUrl(): string | null {
  if (studioEnvironment !== null) return studioEnvironment;
  try {
    const canvas = document.createElement('canvas');
    canvas.width = ENV_WIDTH;
    canvas.height = ENV_HEIGHT;
    const ctx = canvas.getContext('2d');
    if (!ctx) return null;
    // Dim sky above, darker floor below.
    const sky = ctx.createLinearGradient(0, 0, 0, ENV_HEIGHT);
    sky.addColorStop(0, '#c4c7cf');
    sky.addColorStop(0.5, '#9a9ca3');
    sky.addColorStop(1, '#55565c');
    ctx.fillStyle = sky;
    ctx.fillRect(0, 0, ENV_WIDTH, ENV_HEIGHT);
    ctx.globalCompositeOperation = 'lighter';
    paintLight(ctx, KEY_LIGHT.yaw, KEY_LIGHT.pitch, 70, 'rgba(255, 246, 228, 1)');
    paintLight(ctx, KEY_LIGHT.yaw, KEY_LIGHT.pitch, 26, 'rgba(255, 255, 255, 1)');
    paintLight(ctx, FILL_LIGHT.yaw, FILL_LIGHT.pitch, 90, 'rgba(150, 170, 210, 0.55)');
    paintLight(ctx, RIM_LIGHT.yaw, RIM_LIGHT.pitch, 60, 'rgba(255, 255, 255, 0.5)');
    studioEnvironment = canvas.toDataURL('image/png');
  } catch {
    studioEnvironment = null;
  }
  return studioEnvironment;
}

// Light directions: yaw 0 is in front of the model (camera side).
const KEY_LIGHT = { yaw: 35, pitch: 40 };
const FILL_LIGHT = { yaw: -60, pitch: 10 };
const RIM_LIGHT = { yaw: 180, pitch: 30 };

/** `<model-viewer>` attributes for each state. */
export function modelViewerLighting(on: boolean): Record<string, string | number> {
  if (!on) return { 'environment-image': 'neutral', exposure: 1, 'shadow-intensity': 0 };
  return {
    'environment-image': studioEnvironmentUrl() ?? 'legacy',
    exposure: 1.2,
    'shadow-intensity': 1,
    'shadow-softness': 0.6,
  };
}
