import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { type ApiError, toApiError } from "./api";

export interface ApiState<T> {
  data: T | null;
  error: ApiError | null;
  loading: boolean;
  reload: () => void;
}

interface Settled<T> {
  key: string;
  data: T | null;
  error: ApiError | null;
}

/** Fetch on mount and whenever ``deps`` change; aborts stale requests.
 * The previous data stays available while a new request is loading. */
export function useApi<T>(fetcher: (signal: AbortSignal) => Promise<T>, deps: unknown[]): ApiState<T> {
  const [tick, setTick] = useState(0);
  const [settled, setSettled] = useState<Settled<T>>({ key: "", data: null, error: null });
  const fetcherRef = useRef(fetcher);
  useLayoutEffect(() => {
    fetcherRef.current = fetcher;
  });
  const key = JSON.stringify([deps, tick]);

  useEffect(() => {
    const controller = new AbortController();
    fetcherRef.current(controller.signal).then(
      (result) => {
        if (!controller.signal.aborted) setSettled({ key, data: result, error: null });
      },
      (err: unknown) => {
        if (!controller.signal.aborted) setSettled((s) => ({ key, data: s.data, error: toApiError(err) }));
      },
    );
    return () => controller.abort();
  }, [key]);

  const reload = useCallback(() => setTick((t) => t + 1), []);
  const loading = settled.key !== key;
  return { data: settled.data, error: loading ? null : settled.error, loading, reload };
}
