import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { formatLineTime, parseTranscript, transcriptToSrt, type Transcript } from '../transcript';

interface TranscriptViewProps {
  /** URL of the transcript JSON. */
  src: string;
  /** File name without extension, for downloads. */
  name: string;
}

/** The result area of a 音频转歌词 card: timed lyric lines plus downloads. */
export function TranscriptView({ src, name }: TranscriptViewProps) {
  const { t } = useTranslation();
  const [transcript, setTranscript] = useState<Transcript | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    setTranscript(null);
    setFailed(false);
    fetch(src, { signal: controller.signal })
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error(String(res.status)))))
      .then((raw) => {
        const parsed = parseTranscript(raw);
        setTranscript(parsed);
        setFailed(!parsed);
      })
      .catch(() => {
        if (!controller.signal.aborted) setFailed(true);
      });
    return () => controller.abort();
  }, [src]);

  const downloadSrt = () => {
    if (!transcript) return;
    const url = URL.createObjectURL(new Blob([transcriptToSrt(transcript)], { type: 'application/x-subrip' }));
    const link = document.createElement('a');
    link.href = url;
    link.download = `${name}.srt`;
    link.click();
    URL.revokeObjectURL(url);
  };

  if (!transcript) {
    return (
      <div className="lab-transcript-empty">
        {t(failed ? 'director.lab.transcriptLoadFailed' : 'director.lab.transcriptLoading')}
      </div>
    );
  }
  return (
    <div className="lab-transcript nodrag">
      {transcript.corrected && (
        <div className="lab-transcript-note" data-testid="lab-transcript-corrected">
          {t('director.lab.transcriptCorrected')}
        </div>
      )}
      <div className="lab-transcript-lines nowheel" data-testid="lab-transcript-lines">
        {transcript.lines.map((line, i) => (
          <div className="lab-transcript-line" key={i}>
            <span
              className="lab-transcript-time"
              title={line.estimated ? t('director.lab.transcriptEstimated') : undefined}
            >
              {line.estimated ? '~' : ''}
              {formatLineTime(line.start)}
            </span>
            <span>{line.text}</span>
          </div>
        ))}
      </div>
      <div className="lab-transcript-actions">
        <button type="button" onClick={downloadSrt} data-testid="lab-transcript-download-srt">
          {t('director.lab.transcriptDownloadSrt')}
        </button>
        <a href={src} download={`${name}.json`} data-testid="lab-transcript-download-json">
          {t('director.lab.transcriptDownloadJson')}
        </a>
      </div>
    </div>
  );
}
