// 升级到 2K (videoUpscale): server error codes with localized text.
const ERROR_CODES = new Set([
  'UPSCALE_NOT_SUPPORTED',
  'UPSCALE_NO_INPUT',
  'UPSCALE_ALREADY_2K',
  'UPSCALE_NOT_GENERATED',
]);

/** i18n key for a 2K-upgrade error code; null for any other error. */
export function upscaleErrorKey(code: string): string | null {
  return ERROR_CODES.has(code) ? `director.lab.upscaleError.${code}` : null;
}
