import { useTranslation } from 'react-i18next';
import { useLabLighting } from '../labLighting';

const bulbIcon = (
  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
    <path d="M9 18h6M10 21h4" />
    <path d="M12 3a6 6 0 0 0-3.6 10.8c.6.5 1 1.2 1 2V16h5.2v-.2c0-.8.4-1.5 1-2A6 6 0 0 0 12 3Z" />
  </svg>
);

/** Turns the lab's model lighting on or off (see labLighting.ts). Used on
 *  the canvas toolrail and in the enlarged model viewer. */
export function LightingToggle({ className, testId }: { className: string; testId: string }) {
  const { t } = useTranslation();
  const [on, setOn] = useLabLighting();
  const label = on ? t('gameWorkshop.lab.lighting.turnOff') : t('gameWorkshop.lab.lighting.turnOn');
  return (
    <button
      type="button"
      className={`${className}${on ? ' game-lab-lighting--on' : ''}`}
      title={label}
      aria-label={label}
      aria-pressed={on}
      onClick={() => setOn(!on)}
      data-testid={testId}
      data-variant={on ? 'on' : 'off'}
    >
      {bulbIcon}
    </button>
  );
}
