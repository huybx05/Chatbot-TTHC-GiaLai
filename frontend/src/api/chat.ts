import type { ProcedureDocument } from "../data/chatTypes";
import type { ChatRequest, ChatResponse } from "../types/chat";
import { API_BASE_URL } from "./config";
import { request } from "./http";

/** POST /chat — gửi câu hỏi, nhận câu trả lời kèm citation (dùng cho trang quản trị). */
export function askChat(payload: ChatRequest): Promise<ChatResponse> {
  return request<ChatResponse>("/chat", { method: "POST", body: payload, timeoutMs: 90_000 });
}

/** Kết quả của một lượt stream — đủ để dựng lại đúng frame chat như đường không stream. */
export interface StreamResult {
  answer: string;
  /** ID message do sự kiện `done` trả về, dùng cho like/dislike. */
  messageId?: string;
  meta: {
    status: "answered" | "clarify" | "abstained";
    procedure: { procedure_code: string; procedure_name: string } | null;
    citations: { title: string; url: string; section: string }[];
    options: { value: string; label: string; hint?: string }[];
    documents?: ProcedureDocument[];
    /** ID message đã lưu trong PostgreSQL; dùng cho feedback. */
    message_id?: string;
    /** `true` = câu trả lời phát lại từ cache (không gọi mô hình lần này). */
    cached?: boolean;
    /** FAQ gợi ý tiếp theo, tối đa 3. */
    suggestions?: { id: string; question: string }[];
  } | null;
  /** `false` = mô hình không phát mẩu nào (câu hỏi lại, từ chối, hoặc lỗi) — chữ đến một lần. */
  streamed: boolean;
}

/**
 * Gọi `POST /chat/stream` và phát từng mẩu chữ cho nơi gọi.
 *
 * Vì sao không dùng `EventSource`: nó chỉ gửi được GET, mà câu hỏi phải nằm trong body. Nên đọc
 * luồng bằng `fetch` rồi tự tách frame SSE — định dạng chỉ có hai dòng `event:` và `data:`.
 *
 * Trả về kết quả đầy đủ sau khi luồng đóng, để giao diện chốt lại lần cuối (đề phòng mẩu cuối
 * bị mất do mạng đứt).
 */
export async function askChatStream(
  payload: ChatRequest,
  hooks: {
    onMeta?: (meta: NonNullable<StreamResult["meta"]>) => void;
    onDelta?: (text: string) => void;
    signal?: AbortSignal;
  } = {},
): Promise<StreamResult> {
  const response = await fetch(`${API_BASE_URL}/chat/stream`, {
    method: "POST",
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
    },
    body: JSON.stringify(payload),
    signal: hooks.signal,
  });

  if (!response.ok || !response.body) {
    // Lỗi ở tầng HTTP (422/429/503) — đọc `detail` như đường không stream để hiện đúng nguyên nhân.
    let message = `Máy chủ trả lỗi ${response.status}.`;
    try {
      const data = (await response.json()) as { detail?: unknown };
      if (typeof data.detail === "string" && data.detail.trim()) {
        message = data.detail;
      }
    } catch {
      // body không phải JSON — giữ thông điệp mặc định
    }
    throw new Error(message);
  }

  const result: StreamResult = { answer: "", meta: null, streamed: false };
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  const handleFrame = (frame: string) => {
    let event = "";
    let data = "";
    for (const line of frame.split("\n")) {
      if (line.startsWith("event: ")) event = line.slice(7).trim();
      else if (line.startsWith("data: ")) data += line.slice(6);
    }
    if (!event || !data) return;

    const parsed = JSON.parse(data) as Record<string, unknown>;
    if (event === "meta") {
      result.meta = parsed as unknown as StreamResult["meta"];
      hooks.onMeta?.(result.meta as NonNullable<StreamResult["meta"]>);
    } else if (event === "delta") {
      const piece = String(parsed.text ?? "");
      result.answer += piece;
      hooks.onDelta?.(piece);
    } else if (event === "done") {
      // `done` là bản chốt: nếu nội dung lệch với những gì đã nhận, tin bản chốt.
      result.answer = String(parsed.answer ?? result.answer);
      result.streamed = Boolean(parsed.streamed);
      if (typeof parsed.message_id === "string") {
        result.messageId = parsed.message_id;
      }
    } else if (event === "error") {
      throw new Error(String(parsed.message ?? "Luồng trả lời bị đứt."));
    }
  };

  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    // Khung SSE ngăn nhau bằng một dòng trống.
    let index = buffer.indexOf("\n\n");
    while (index >= 0) {
      handleFrame(buffer.slice(0, index));
      buffer = buffer.slice(index + 2);
      index = buffer.indexOf("\n\n");
    }
  }
  if (buffer.trim()) handleFrame(buffer);

  return result;
}
