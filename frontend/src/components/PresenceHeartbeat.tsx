import { useEffect } from "react";

import {
  createTabId,
  getOrCreateVisitorId,
  leavePresence,
  pingPresence,
} from "../api/visits";

/**
 * Một heartbeat duy nhất cho toàn bộ ứng dụng.
 *
 * Không phụ thuộc ChatPage hay Admin: mở bất kỳ trang nào cũng được tính.
 */
export default function PresenceHeartbeat() {
  useEffect(() => {
    const visitorId = getOrCreateVisitorId();
    const tabId = createTabId();

    const ping = () => {
      void pingPresence(visitorId, tabId).catch(() => {
        // Presence lỗi không được ảnh hưởng giao diện.
      });
    };

    ping();
    const timer = window.setInterval(ping, 5_000);
    const leave = () => leavePresence(visitorId, tabId);
    window.addEventListener("pagehide", leave);

    return () => {
      window.clearInterval(timer);
      window.removeEventListener("pagehide", leave);
      leave();
    };
  }, []);

  return null;
}
