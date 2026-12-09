import { useEffect, useRef, useState } from 'react';
import { projectRegistryClient } from '../../features/workspace/projectRegistryClient';

export type MicrovmColor = 'green' | 'blue' | 'orange' | 'gray';

const POLL_INTERVAL_MS = 7000;

/**
 * Polls `project.get_microvm_status` for the given session ids and returns a
 * `session_id -> color` map. Sessions with no Firecracker sandbox (or one the
 * backend couldn't reach) are simply absent from the result, not forced into
 * one of the colors.
 */
export function useMicrovmStatus(sessionIds: string[]): Record<string, MicrovmColor> {
  const [status, setStatus] = useState<Record<string, MicrovmColor>>({});
  const idsRef = useRef<string[]>(sessionIds);
  idsRef.current = sessionIds;

  useEffect(() => {
    let cancelled = false;
    let inFlight = false;

    const poll = async () => {
      if (inFlight || idsRef.current.length === 0) return;
      inFlight = true;
      try {
        const result = await projectRegistryClient.getMicrovmStatus(idsRef.current);
        if (!cancelled) setStatus(result.status ?? {});
      } catch {
        // Best-effort: leave the previous status map in place on failure.
      } finally {
        inFlight = false;
      }
    };

    void poll();
    const intervalId = window.setInterval(() => void poll(), POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(intervalId);
    };
    // Re-polling cadence is independent of which exact ids changed; the ref
    // always carries the latest batch when the interval fires.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionIds.join(',')]);

  return status;
}
