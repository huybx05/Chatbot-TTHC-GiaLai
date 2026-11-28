import { type ReactNode } from "react";

import type { ProcedureDocument } from "../data/chatTypes";

/**
 * Hiển thị văn bản do mô hình sinh: `**in đậm**` và các dòng `- gạch đầu dòng`.
 *
 * Ngoài ra marker `{{file:<id>}}` được render thành chip tải mẫu nếu frontend có
 * metadata file tương ứng. Marker không có metadata bị bỏ, không hiện id thô.
 */
export function RichText({
  text,
  className = "",
  fileMap,
}: {
  text: string;
  className?: string;
  fileMap?: Record<string, ProcedureDocument>;
}) {
  return <div className={className}>{formatRichText(text, fileMap)}</div>;
}

function FileChip({
  file,
  fileName,
}: {
  file: ProcedureDocument;
  fileName?: string;
}) {
  return (
    <a
      href={file.download_url}
      download={file.file_name}
      className="ml-2 inline-flex items-center gap-1 align-middle text-[12px] font-medium text-primary no-underline transition-colors hover:bg-orange-50 hover:text-orange-700"
      title={`Tải ${fileName || file.file_name}`}
    >
      <span className="flex h-3 w-3 shrink-0 items-center justify-center">
        <span className="material-symbols-outlined text-[12px] leading-none">download</span>
      </span>
      <span className="underline decoration-primary/40 underline-offset-2">
        Tải biểu mẫu
      </span>
      <span className="text-text-primary no-underline">
        — {fileName || file.file_name}
      </span>
    </a>
  );
}

function render_inline(
  lineText: string,
  fileMap?: Record<string, ProcedureDocument>,
  keyPrefix = "",
): ReactNode[] {
  const parts = lineText.split(
    /(\*\*[^*]+\*\*|\[[^\]]+\]\(https?:\/\/[^)]+\)|\{\{file:[^}]+\}\})/g,
  );
  return parts
    .map((part, index) => {
      if (part.startsWith("**") && part.endsWith("**")) {
        return <strong key={`${keyPrefix}-bold-${index}`}>{part.slice(2, -2)}</strong>;
      }
      const link = part.match(/^\[([^\]]+)\]\((https?:\/\/[^)]+)\)$/);
      if (link) {
        return (
          <a
            key={`${keyPrefix}-link-${index}`}
            href={link[2]}
            target="_blank"
            rel="noreferrer"
            className="text-primary underline decoration-primary/40 underline-offset-2 hover:text-orange-700"
          >
            {link[1]}
          </a>
        );
      }
      const marker = part.match(/^\{\{file:([^}]+)\}\}$/);
      if (marker) {
        const file = fileMap?.[marker[1]];
        return file ? (
          <FileChip key={`${keyPrefix}-file-${marker[1]}-${index}`} file={file} />
        ) : null;
      }
      return <span key={`${keyPrefix}-text-${index}`}>{part}</span>;
    })
    .filter((part) => part !== null);
}

function render_text(
  lineText: string,
  fileMap?: Record<string, ProcedureDocument>,
): ReactNode {
  // Một dòng có thể chứa NHIỀU cụm "File mẫu: {{file:id}} — tên file".
  // Không dùng regex neo `$` cho cả dòng: tên file sẽ nuốt luôn các marker phía sau.
  const attachment = /File mẫu:\s*\{\{file:([^}]+)\}\}\s*[—–-]\s*(.*?)(?=\s+File mẫu:|$)/g;
  const nodes: ReactNode[] = [];
  let cursor = 0;
  let match: RegExpExecArray | null;
  let index = 0;

  while ((match = attachment.exec(lineText)) !== null) {
    if (match.index > cursor) {
      nodes.push(...render_inline(lineText.slice(cursor, match.index), fileMap, `before-${index}`));
    }

    const fileId = match[1];
    const fileName = match[2].trim();
    const file = fileMap?.[fileId];
    nodes.push(
      file ? (
        <FileChip key={`attachment-${fileId}-${index}`} file={file} fileName={fileName} />
      ) : (
        <span key={`attachment-text-${fileId}-${index}`}>{fileName}</span>
      ),
    );

    cursor = attachment.lastIndex;
    index += 1;
  }

  if (cursor < lineText.length) {
    nodes.push(...render_inline(lineText.slice(cursor), fileMap, "tail"));
  }

  return nodes.length ? nodes : lineText;
}

function formatRichText(
  text: string,
  fileMap?: Record<string, ProcedureDocument>,
): ReactNode {
  const lines = text.split("\n");
  const blocks: ReactNode[] = [];
  let listItems: string[] = [];

  const flushList = () => {
    if (!listItems.length) return;
    blocks.push(
      <ul key={`ds-${blocks.length}`} className="my-1 list-disc space-y-1 pl-5">
        {listItems.map((item, i) => (
          <li key={i}>{render_text(item, fileMap)}</li>
        ))}
      </ul>,
    );
    listItems = [];
  };

  for (const line of lines) {
    const lineText = line.trimEnd();
    if (/^\s*[-•*]\s+/.test(lineText)) {
      listItems.push(lineText.replace(/^\s*[-•*]\s+/, ""));
      continue;
    }
    flushList();
    if (!lineText.trim()) continue;
    blocks.push(
      <p key={`p-${blocks.length}`} className="my-1">
        {render_text(lineText, fileMap)}
      </p>,
    );
  }
  flushList();
  return blocks;
}
