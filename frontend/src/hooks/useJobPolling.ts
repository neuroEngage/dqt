import { useEffect, useRef, useState } from "react";
import { apiClient, unwrap } from "../api/client";
import type { components } from "../api/schema";

export type JobInfo = components["schemas"]["JobInfo"];

const TERMINAL_STATUSES = new Set(["succeeded", "failed", "cancelled"]);

export function useJobPolling(jobId: string | null, intervalMs = 1500) {
  const [job, setJob] = useState<JobInfo | null>(null);
  const [error, setError] = useState<Error | null>(null);
  const [isPolling, setIsPolling] = useState(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (!jobId) {
      setJob(null);
      setIsPolling(false);
      return;
    }

    let timer: ReturnType<typeof setTimeout> | null = null;
    let cancelled = false;
    setIsPolling(true);
    setError(null);

    const poll = async () => {
      if (cancelled || !mountedRef.current) return;
      try {
        const info = await unwrap(
          apiClient.GET("/api/v1/jobs/{job_id}", {
            params: { path: { job_id: jobId } },
          }),
        );
        if (cancelled || !mountedRef.current) return;
        setJob(info);
        if (TERMINAL_STATUSES.has(info.status)) {
          setIsPolling(false);
          return;
        }
        timer = setTimeout(poll, intervalMs);
      } catch (err) {
        if (cancelled || !mountedRef.current) return;
        setError(err instanceof Error ? err : new Error("Polling failed"));
        setIsPolling(false);
      }
    };

    void poll();

    return () => {
      cancelled = true;
      if (timer !== null) {
        clearTimeout(timer);
      }
      setIsPolling(false);
    };
  }, [jobId, intervalMs]);

  return { job, error, isPolling };
}
