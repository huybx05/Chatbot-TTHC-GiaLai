import { useEffect, useRef, useState } from "react";

import {
  consumeDashboardEvents,
  type DashboardSseEvent,
} from "../api/adminDashboardSse";
import type { DashboardRange } from "../api/admin";

export type DashboardSseStatus = "connecting" | "live" | "reconnecting" | "closed";

/**
 * Kết nối SSE, tự reconnect có backoff. Dashboard nên refetch snapshot
 * khi status chuyển từ reconnecting/connecting sang live.
 */
export function useDashboardEvents(
  onEvent: (event: DashboardSseEvent) => void,
  range: DashboardRange = "24h",
  from = "",
  to = "",
  enabled = true,
) {
  const [status, setStatus] = useState<DashboardSseStatus>("connecting");
  const [lastEventAt, setLastEventAt] = useState<string>("");
  const callbackRef = useRef(onEvent);
  callbackRef.current = onEvent;

  useEffect(() => {
    if (!enabled) {
      setStatus("closed");
      return;
    }
    let disposed = false;
    let controller: AbortController | null = null;
    let retryMs = 1000;

    const run = async () => {
      setStatus("connecting");
      while (!disposed) {
        controller = new AbortController();
        try {
          setStatus((current) => (current === "connecting" ? "connecting" : "reconnecting"));
          await consumeDashboardEvents({
            range,
            from,
            to,
            signal: controller.signal,
            onEvent: (event) => {
              setStatus("live");
              setLastEventAt(new Date().toISOString());
              if (!disposed) callbackRef.current(event);
            },
          });
          if (!disposed) setStatus("reconnecting");
        } catch {
          if (disposed) return;
          setStatus("reconnecting");
        }
        await new Promise((resolve) => window.setTimeout(resolve, retryMs));
        retryMs = Math.min(retryMs * 2, 10_000);
      }
    };

    void run();
    return () => {
      disposed = true;
      controller?.abort();
      setStatus("closed");
    };
  }, [enabled, from, range, to]);

  return { status, lastEventAt };
}
