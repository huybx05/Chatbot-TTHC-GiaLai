import type { ReactNode } from "react";

import { Badge, type BadgeTone } from "./shared.tsx";

export function DashboardSection({
  number,
  title,
  description,
  children,
  id,
}: {
  number: string;
  title: string;
  description: string;
  children: ReactNode;
  id: string;
}) {
  return (
    <section id={id} className="scroll-mt-24 rounded-2xl border border-border-color bg-card-surface p-4 shadow-sm sm:p-5">
      <div className="mb-4 flex items-start gap-3">
        <span className="mt-0.5 inline-flex size-8 shrink-0 items-center justify-center rounded-lg bg-primary-soft text-xs font-bold text-primary">
          {number}
        </span>
        <div className="min-w-0">
          <h2 className="text-lg font-bold tracking-tight text-text-primary">{title}</h2>
          <p className="mt-0.5 text-sm leading-6 text-text-secondary">{description}</p>
        </div>
      </div>
      {children}
    </section>
  );
}

export function DashboardLegend({
  value,
  content,
  audience,
  source,
}: {
  value: string;
  content: string;
  audience: string;
  source: string;
}) {
  return (
    <dl className="mt-3 grid gap-x-4 gap-y-1 rounded-lg border border-border-color/70 bg-secondary-surface/50 px-3 py-2 text-[11.5px] leading-5 text-text-secondary sm:grid-cols-2">
      <div>
        <dt className="inline font-semibold text-text-primary">Giá trị: </dt>
        <dd className="inline">{value}</dd>
      </div>
      <div>
        <dt className="inline font-semibold text-text-primary">Nội dung: </dt>
        <dd className="inline">{content}</dd>
      </div>
      <div>
        <dt className="inline font-semibold text-text-primary">Đối tượng: </dt>
        <dd className="inline">{audience}</dd>
      </div>
      <div>
        <dt className="inline font-semibold text-text-primary">Nguồn: </dt>
        <dd className="inline">{source}</dd>
      </div>
    </dl>
  );
}

export function Panel({
  title,
  description,
  children,
  className = "",
}: {
  title: string;
  description?: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <div className={`rounded-xl border border-border-color/80 bg-card-surface p-3.5 ${className}`}>
      <div className="mb-2">
        <h3 className="text-sm font-bold text-text-primary">{title}</h3>
        {description ? <p className="mt-0.5 text-xs leading-5 text-text-secondary">{description}</p> : null}
      </div>
      {children}
    </div>
  );
}

export function KpiCard({
  label,
  value,
  note,
}: {
  label: string;
  value: string;
  note?: string;
}) {
  return (
    <div className="rounded-xl border border-border-color/80 bg-card-surface p-3.5 shadow-sm">
      <p className="text-[11px] font-bold uppercase tracking-wide text-text-secondary">{label}</p>
      <p className="mt-2 text-2xl font-bold tracking-tight text-text-primary">{value}</p>
      {note ? <p className="mt-1 text-xs leading-5 text-text-secondary">{note}</p> : null}
    </div>
  );
}

export function StatusDot({ status }: { status: string }) {
  const tone: Record<string, string> = {
    ok: "bg-[#2E7D4F]",
    warn: "bg-[#9A6100]",
    down: "bg-danger",
    unknown: "bg-text-secondary/40",
  };
  return <span className={`size-2 rounded-full ${tone[status] ?? "bg-text-secondary/40"}`} />;
}

export function HealthBadge({ status }: { status: string }) {
  const label: Record<string, string> = {
    ok: "Hoạt động",
    warn: "Cảnh báo",
    down: "Lỗi",
    unknown: "Chưa rõ",
  };
  const tone: BadgeTone =
    status === "ok" ? "ok" : status === "down" ? "bad" : status === "warn" ? "warn" : "muted";
  return <Badge tone={tone}>{label[status] ?? "Chưa rõ"}</Badge>;
}

export function EmptyState({ children }: { children: ReactNode }) {
  return (
    <div className="flex min-h-36 items-center justify-center rounded-lg border border-dashed border-border-color bg-secondary-surface/30 px-4 text-center text-sm text-text-secondary">
      {children}
    </div>
  );
}


export function DeltaBadge({
  value,
  previous,
  current,
  goodWhenPositive = true,
}: {
  value: number | null;
  previous?: number | null;
  current?: number | null;
  goodWhenPositive?: boolean;
}) {
  if (previous === 0) {
    if ((current ?? 0) > 0) {
      return (
        <span className="inline-flex items-center whitespace-nowrap rounded-full bg-[#E7F0FA] px-1.5 py-0.5 text-[11px] font-semibold text-[#2563A8]">
          Mới phát sinh
        </span>
      );
    }
    return (
      <span className="whitespace-nowrap text-[10px] font-semibold text-text-secondary">
        Chưa có kỳ trước
      </span>
    );
  }
  if (value === null || !Number.isFinite(value)) {
    return (
      <span
        className="text-[10px] font-semibold text-text-secondary"
        title="Chưa có dữ liệu kỳ trước để so sánh"
      >
        Chưa có kỳ trước
      </span>
    );
  }
  const positive = value >= 0;
  const good = positive === goodWhenPositive;
  return (
    <span
      className={`inline-flex items-center gap-0.5 rounded-full px-1.5 py-0.5 text-[11px] font-semibold ${
        good ? "bg-[#E7F4EC] text-[#2E7D4F]" : "bg-danger-surface text-danger"
      }`}
      title="So với kỳ trước cùng độ dài"
    >
      {positive ? "+" : ""}
      {value.toLocaleString("vi-VN", { maximumFractionDigits: 1 })}%
    </span>
  );
}
