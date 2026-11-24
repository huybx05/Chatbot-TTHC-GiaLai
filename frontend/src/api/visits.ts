import { API_BASE_URL } from "./config";
import { request } from "./http";

const VISITOR_KEY = "gialai_chatbot_visitor_id";

/** Mã ẩn danh ổn định theo trình duyệt, dùng để đếm khách chưa chat. */
export function getOrCreateVisitorId(): string {
  try {
    const existing = window.localStorage.getItem(VISITOR_KEY);
    if (existing) return existing;
    const created = crypto.randomUUID();
    window.localStorage.setItem(VISITOR_KEY, created);
    return created;
  } catch {
    return crypto.randomUUID();
  }
}

export function createTabId(): string {
  // Không lưu sessionStorage: tab duplicate có thể copy tab_id và xóa nhầm tab khác.
  return crypto.randomUUID();
}

export function recordPageVisit(visitorId?: string) {
  return request<{ recorded: boolean }>("/api/v1/visits", {
    method: "POST",
    body: visitorId ? { visitor_id: visitorId } : {},
  });
}

export function pingPresence(visitorId: string, tabId: string) {
  return request<{ active_visitors: number }>("/api/v1/presence/ping", {
    method: "POST",
    body: { visitor_id: visitorId, tab_id: tabId },
  });
}

/** Gửi leave khi tab đóng; keepalive để request còn cơ hội hoàn tất. */
export function leavePresence(visitorId: string, tabId: string): void {
  void fetch(`${API_BASE_URL}/api/v1/presence/leave`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ visitor_id: visitorId, tab_id: tabId }),
    keepalive: true,
  }).catch(() => {
    // TTL 45 giây sẽ dọn nếu browser không gửi được.
  });
}
