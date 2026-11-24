import { API_BASE_URL } from "./config";
import type { DashboardRange } from "./admin";

export type DashboardSseEvent = {
  event: string;
  [key: string]: unknown;
};

type StreamOptions = {
  range?: DashboardRange;
  from?: string;
  to?: string;
  signal: AbortSignal;
  onEvent: (event: DashboardSseEvent) => void;
};

function parseBlock(block: string): DashboardSseEvent | null {
  let event = "message";
  const data: string[] = [];
  for (const line of block.split(/\r?\n/)) {
    if (line.startsWith("event:")) event = line.slice(6).trim();
    if (line.startsWith("data:")) data.push(line.slice(5).trim());
  }
  if (!data.length) return null;
  try {
    const payload = JSON.parse(data.join("\n")) as Record<string, unknown>;
    return { ...payload, event };
  } catch {
    return null;
  }
}

/**
 * Đọc SSE bằng fetch để có thể dùng cookie auth và AbortSignal.
 * Hàm trả về khi server đóng stream; caller quyết định reconnect.
 */
export async function consumeDashboardEvents({
  range = "24h",
  from = "",
  to = "",
  signal,
  onEvent,
}: StreamOptions): Promise<void> {
  const params = new URLSearchParams({ range });
  if (range === "custom" && from && to) {
    params.set("from", from);
    params.set("to", to);
  }
  const response = await fetch(
    `${API_BASE_URL}/api/admin/dashboard/events?${params.toString()}`,
    {
      credentials: "include",
      headers: { Accept: "text/event-stream" },
      signal,
    },
  );
  if (!response.ok || !response.body) {
    throw new Error(`SSE HTTP ${response.status}`);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let boundary = buffer.indexOf("\n\n");
    while (boundary >= 0) {
      const event = parseBlock(buffer.slice(0, boundary));
      buffer = buffer.slice(boundary + 2);
      if (event) onEvent(event);
      boundary = buffer.indexOf("\n\n");
    }
  }
}
