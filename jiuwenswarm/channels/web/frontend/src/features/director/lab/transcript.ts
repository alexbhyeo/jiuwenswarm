/** Timestamped transcript saved by the server (director_transcribe.py).
 *  Times are seconds from the start of the source audio. */
export interface TranscriptLine {
  start: number;
  end: number;
  text: string;
  /** The time was guessed: nothing was recognized at this lyric line. */
  estimated?: boolean;
}

export interface Transcript {
  /** Words and line breaks come from the lyrics the user provided. */
  corrected: boolean;
  language: string;
  duration: number;
  text: string;
  lines: TranscriptLine[];
  words: { start: number; end: number; word: string }[];
}

/** Validates the fetched file; null when it is not a transcript. */
export function parseTranscript(raw: unknown): Transcript | null {
  const data = raw as Partial<Transcript> | null;
  if (!data || typeof data !== 'object' || !Array.isArray(data.lines)) return null;
  return {
    corrected: data.corrected === true,
    language: data.language ?? '',
    duration: data.duration ?? 0,
    text: data.text ?? '',
    lines: data.lines,
    words: Array.isArray(data.words) ? data.words : [],
  };
}

function pad(value: number, width = 2): string {
  return String(value).padStart(width, '0');
}

/** `01:05.3`, shown next to each line on the card. */
export function formatLineTime(seconds: number): string {
  const tenths = Math.round(seconds * 10);
  return `${pad(Math.floor(tenths / 600))}:${pad(Math.floor(tenths / 10) % 60)}.${tenths % 10}`;
}

function formatSrtTime(seconds: number): string {
  const ms = Math.round(seconds * 1000);
  const total = Math.floor(ms / 1000);
  return `${pad(Math.floor(total / 3600))}:${pad(Math.floor(total / 60) % 60)}:${pad(total % 60)},${pad(ms % 1000, 3)}`;
}

/** SRT subtitles, one cue per lyric line. */
export function transcriptToSrt(transcript: Transcript): string {
  return transcript.lines
    .map((line, i) => `${i + 1}\n${formatSrtTime(line.start)} --> ${formatSrtTime(line.end)}\n${line.text}\n`)
    .join('\n');
}

const ERROR_CODES = new Set([
  'TRANSCRIBE_NOT_CONFIGURED',
  'TRANSCRIBE_NO_INPUT',
  'TRANSCRIBE_AUTH',
  'TRANSCRIBE_BAD_AUDIO',
  'TRANSCRIBE_TOO_LONG',
  'TRANSCRIBE_NO_SPEECH',
  'TRANSCRIBE_NO_TIMESTAMPS',
  'TRANSCRIBE_FAILED',
  'TRANSCRIBE_LYRICS_MISMATCH',
  'TRANSCRIBE_LYRICS_TOO_LONG',
]);

/** i18n key for a transcription error code; null for any other error. */
export function transcribeErrorKey(code: string): string | null {
  return ERROR_CODES.has(code) ? `director.lab.transcribeError.${code}` : null;
}
