import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { EChartsCoreOption } from "echarts/core";
import { Link } from "react-router-dom";

import {
  getAdminCostSummary,
  getAdminDashboardAnalytics,
  getAdminDashboardOverview,
  getAdminSystemStatus,
  type AdminCostSummary,
  type AdminDashboardAnalytics,
  type AdminDashboardOverview,
  type AdminSystemStatus,
  type DashboardRange,
} from "../../api/admin";
import { LazyDashboardChart as DashboardChart } from "../../components/admin/LazyDashboardChart";
import { useDashboardEvents } from "../../hooks/useDashboardEvents";
import { Badge } from "./shared.tsx";
import {
  DashboardSection,
  DeltaBadge,
  EmptyState,
  HealthBadge,
  KpiCard,
  Panel,
  StatusDot,
} from "./DashboardWidgets";

type RangeKey = DashboardRange;
type TrafficMetric = "both" | "questions" | "visits" | "visitors";
type TrafficAudience = "all" | "users" | "guests";

const RANGE_OPTIONS: Array<{ value: RangeKey; label: string }> = [
  { value: "1h", label: "1 giờ gần nhất" },
  { value: "24h", label: "24 giờ gần nhất" },
  { value: "7d", label: "7 ngày gần nhất" },
  { value: "30d", label: "30 ngày gần nhất" },
  { value: "90d", label: "90 ngày gần nhất" },
  { value: "custom", label: "Tùy chỉnh khoảng thời gian" },
];

const LOCAL_TZ = "Asia/Ho_Chi_Minh";
const MAX_CUSTOM_DAYS = 365;

function localToday(): string {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: LOCAL_TZ,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date());
}

function daysAgo(days: number): string {
  const date = new Date();
  date.setDate(date.getDate() - days);
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: LOCAL_TZ,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(date);
}

const COLORS = {
  primary: "#a54e2d",
  gold: "#d4a23a",
  green: "#2E7D4F",
  blue: "#2563A8",
  red: "#b2463b",
  muted: "#6a625b",
  line: "#e6ddd2",
};

const STATUS_META: Record<string, { label: string; color: string }> = {
  answered: { label: "Trả lời thành công", color: COLORS.green },
  clarify: { label: "Cần hỏi lại", color: COLORS.gold },
  abstained: { label: "Từ chối", color: COLORS.red },
  error: { label: "Lỗi", color: "#7c3aed" },
};

const SOURCE_META: Record<string, string> = {
  faq: "FAQ",
  faq_global: "FAQ toàn cục",
  hybrid: "Hybrid",
  fact_lookup: "Fact lookup",
  graph: "Graph",
  none: "Không truy xuất",
};

const SOURCE_OPTIONS = [
  { value: "faq", label: "FAQ" },
  { value: "faq_global", label: "FAQ toàn cục" },
  { value: "hybrid", label: "Hybrid" },
  { value: "fact_lookup", label: "Fact lookup" },
  { value: "graph", label: "Graph" },
  { value: "none", label: "Không truy xuất" },
];

function canonicalSource(value: string): string {
  const key = (value || "").trim().toLowerCase();
  return key in SOURCE_META ? key : "none";
}

function sourceLabel(value: string): string {
  return SOURCE_META[canonicalSource(value)] ?? "Không truy xuất";
}

function formatNumber(value?: number | null): string {
  return typeof value === "number" && Number.isFinite(value)
    ? value.toLocaleString("vi-VN")
    : "-";
}

function formatPercent(value?: number | null): string {
  return typeof value === "number" && Number.isFinite(value)
    ? `${value.toLocaleString("vi-VN", { maximumFractionDigits: 1 })}%`
    : "-";
}

function formatMs(value?: number | null): string {
  return typeof value === "number" && Number.isFinite(value)
    ? `${value.toLocaleString("vi-VN", { maximumFractionDigits: 0 })} ms`
    : "-";
}

function formatUsd(value?: number | null): string {
  return typeof value === "number" && Number.isFinite(value)
    ? `$${value.toLocaleString("en-US", {
        minimumFractionDigits: 2,
        maximumFractionDigits: 4,
      })}`
    : "-";
}

function formatDateTimeFull(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString("vi-VN", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function formatDateTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "-";
  return date.toLocaleString("vi-VN", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatShortDate(value: string): string {
  return value.split("-").reverse().join("/");
}

function formatWindowSummary(
  fromValue: string | undefined,
  toValue: string | undefined,
  inclusiveEnd = false,
): string {
  if (!fromValue || !toValue) return "";
  const from = new Date(fromValue);
  let to = new Date(toValue);
  if (Number.isNaN(from.getTime()) || Number.isNaN(to.getTime())) return "";
  if (inclusiveEnd) to = new Date(to.getTime() - 1);
  const formatter = new Intl.DateTimeFormat("vi-VN", {
    timeZone: LOCAL_TZ,
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
  return `${formatter.format(from)} – ${formatter.format(to)}`;
}

function bucketLabel(value: string, unit: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  if (unit === "day" || unit === "week") {
    return date.toLocaleDateString("vi-VN", { day: "2-digit", month: "2-digit" });
  }
  if (unit === "minute") {
    return date.toLocaleTimeString("vi-VN", { hour: "2-digit", minute: "2-digit" });
  }
  return date.toLocaleTimeString("vi-VN", { hour: "2-digit", minute: "2-digit" });
}

function statusLabel(status: string): string {
  return STATUS_META[status]?.label ?? (status || "Chưa rõ");
}

function statusTone(status: string): "ok" | "warn" | "bad" | "muted" {
  if (status === "answered") return "ok";
  if (status === "clarify") return "warn";
  if (status === "abstained" || status === "error") return "bad";
  return "muted";
}

function msAxisLabel(value: number): string {
  return value.toLocaleString("vi-VN", { maximumFractionDigits: 0 });
}

function chartBase(): EChartsCoreOption {
  return {
    textStyle: { fontFamily: "Inter, Arial, sans-serif", color: COLORS.muted },
    animationDuration: 250,
    grid: { left: 12, right: 14, top: 32, bottom: 28, containLabel: true },
    tooltip: {
      trigger: "axis",
      backgroundColor: "#fffdf9",
      borderColor: COLORS.line,
      textStyle: { color: "#2e2e2e", fontSize: 12 },
    },
    legend: {
      top: 0,
      right: 0,
      textStyle: { color: COLORS.muted, fontSize: 11 },
      itemWidth: 12,
      itemHeight: 8,
    },
  };
}

function lineOption(
  labels: string[],
  series: Array<{ name: string; data: Array<number | null>; color: string }>,
  smooth = true,
  yAxisFormatter?: (value: number) => string,
): EChartsCoreOption {
  return {
    ...chartBase(),
    xAxis: {
      type: "category",
      data: labels,
      boundaryGap: false,
      axisLine: { lineStyle: { color: COLORS.line } },
      axisTick: { show: false },
      axisLabel: { color: COLORS.muted, fontSize: 10 },
    },
    yAxis: {
      type: "value",
      splitLine: { lineStyle: { color: COLORS.line } },
      axisLabel: {
        color: COLORS.muted,
        fontSize: 10,
        ...(yAxisFormatter ? { formatter: yAxisFormatter } : {}),
      },
    },
    series: series.map((item) => ({
      name: item.name,
      type: "line",
      smooth,
      showSymbol: true,
      symbol: "circle",
      symbolSize: 7,
      connectNulls: false,
      data: item.data,
      itemStyle: { color: item.color, borderColor: "#fffdf9", borderWidth: 1 },
      lineStyle: { width: 2.5, color: item.color },
      areaStyle: { color: item.color, opacity: 0.08 },
    })),
  } as EChartsCoreOption;
}

function barOption(
  labels: string[],
  values: number[],
  name: string,
  color = COLORS.primary,
): EChartsCoreOption {
  return {
    ...chartBase(),
    grid: { left: 12, right: 14, top: 24, bottom: 48, containLabel: true },
    xAxis: {
      type: "category",
      data: labels,
      axisLine: { lineStyle: { color: COLORS.line } },
      axisTick: { show: false },
      axisLabel: { color: COLORS.muted, fontSize: 10, rotate: labels.length > 6 ? 25 : 0 },
    },
    yAxis: {
      type: "value",
      splitLine: { lineStyle: { color: COLORS.line } },
      axisLabel: { color: COLORS.muted, fontSize: 10 },
    },
    series: [
      {
        name,
        type: "bar",
        data: values,
        barMaxWidth: 30,
        itemStyle: { color, borderRadius: [4, 4, 0, 0] },
      },
    ],
  } as EChartsCoreOption;
}

function CompareRow({
  label,
  current,
  previous,
  delta,
  formatter = formatNumber,
  goodWhenPositive = true,
}: {
  label: string;
  current: number | null;
  previous: number | null;
  delta: number | null;
  formatter?: (value: number | null) => string;
  goodWhenPositive?: boolean;
}) {
  return (
    <tr className="border-b border-border-color/50 text-sm last:border-0">
      <td className="py-2 pr-2 text-text-secondary">{label}</td>
      <td className="px-2 py-2 text-right tabular-nums text-text-secondary">{formatter(previous)}</td>
      <td className="px-2 py-2 text-right font-semibold tabular-nums">{formatter(current)}</td>
      <td className="py-2 pl-2 text-right">
        <DeltaBadge
          value={delta}
          previous={previous}
          current={current}
          goodWhenPositive={goodWhenPositive}
        />
      </td>
    </tr>
  );
}

export default function OverviewPage() {
  const [range, setRange] = useState<RangeKey>("24h");
  const [customOpen, setCustomOpen] = useState(false);
  const [customFrom, setCustomFrom] = useState(daysAgo(7));
  const [customTo, setCustomTo] = useState(localToday());
  const [appliedCustom, setAppliedCustom] = useState<{ from: string; to: string } | null>(null);
  const [customError, setCustomError] = useState("");
  const previousRangeRef = useRef<RangeKey>("24h");
  const abortRef = useRef<AbortController | null>(null);
  const requestIdRef = useRef(0);
  const [status, setStatus] = useState<AdminSystemStatus | null>(null);
  const [overview, setOverview] = useState<AdminDashboardOverview | null>(null);
  const [analytics, setAnalytics] = useState<AdminDashboardAnalytics | null>(null);
  const [costSummary, setCostSummary] = useState<AdminCostSummary | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [failed, setFailed] = useState(false);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);
  const [trafficView, setTrafficView] = useState<TrafficMetric>("both");
  const [trafficAudience, setTrafficAudience] = useState<TrafficAudience>("all");
  const [ragSource, setRagSource] = useState("all");
  const [costStage, setCostStage] = useState("all");
  const [recentStatus, setRecentStatus] = useState("all");

  const hasCustom = range === "custom" && appliedCustom !== null;
  const effectiveRange: DashboardRange = range === "custom" ? "custom" : range;
  const queryFrom = hasCustom ? appliedCustom.from : "";
  const queryTo = hasCustom ? appliedCustom.to : "";

  const loadData = useCallback(
    async (silent = false) => {
      if (range === "custom" && !appliedCustom) {
        setRefreshing(false);
        return;
      }
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      const requestId = requestIdRef.current + 1;
      requestIdRef.current = requestId;
      if (!silent) setRefreshing(true);

      const [statusResult, overviewResult, analyticsResult, costResult] =
        await Promise.allSettled([
          getAdminSystemStatus(controller.signal),
          getAdminDashboardOverview(effectiveRange, queryFrom, queryTo, controller.signal),
          getAdminDashboardAnalytics(effectiveRange, queryFrom, queryTo, controller.signal),
          getAdminCostSummary(controller.signal),
        ]);
      if (requestId !== requestIdRef.current || controller.signal.aborted) return;

      if (statusResult.status === "fulfilled") setStatus(statusResult.value);
      if (overviewResult.status === "fulfilled") setOverview(overviewResult.value);
      if (analyticsResult.status === "fulfilled") setAnalytics(analyticsResult.value);
      if (costResult.status === "fulfilled") setCostSummary(costResult.value);
      setFailed(
        statusResult.status === "rejected" &&
          overviewResult.status === "rejected" &&
          analyticsResult.status === "rejected" &&
          costResult.status === "rejected",
      );
      setUpdatedAt(new Date());
      if (!silent) setRefreshing(false);
    },
    [appliedCustom, effectiveRange, queryFrom, queryTo, range],
  );

  useEffect(() => {
    if (range === "custom" && !appliedCustom) return;
    void loadData();
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") void loadData(true);
    }, 5_000);
    return () => {
      window.clearInterval(timer);
      abortRef.current?.abort();
    };
  }, [appliedCustom, loadData, range]);

  const { status: liveStatus } = useDashboardEvents(
    (event) => {
      if (event.event === "chat.completed") {
        void loadData(true);
        return;
      }
      if (event.event !== "dashboard.snapshot") return;
      const snapshot = event as unknown as AdminDashboardOverview;
      if (!snapshot?.kpis) return;
      const previousAt = Date.parse(overview?.generated_at ?? "");
      const nextAt = Date.parse(snapshot.generated_at ?? "");
      if (Number.isFinite(previousAt) && Number.isFinite(nextAt) && previousAt > nextAt) {
        return;
      }
      setOverview(snapshot);
      setUpdatedAt(new Date());
    },
    effectiveRange,
    queryFrom,
    queryTo,
    range !== "custom" || hasCustom,
  );

  const kpis = overview?.kpis;
  const statusCounts = overview?.status_counts;
  const pg = status?.services.postgresql;
  const neo4j = status?.services.neo4j;
  const es = status?.services.elasticsearch;
  const qdrant = status?.services.qdrant;
  const qdrantSemantic = qdrant?.collections?.semantic;

  const procedures = pg?.counts?.procedures ?? null;
  const chunks = pg?.counts?.sections ?? null;
  const faq = pg?.counts?.faq ?? null;
  const usersTotal = pg?.counts?.users_total ?? null;
  const usersClient = pg?.counts?.users_client ?? null;
  const usersAdmin =
    usersTotal !== null && usersClient !== null ? usersTotal - usersClient : null;
  const nodes = neo4j?.counts?.nodes ?? null;
  const relationships = neo4j?.counts?.relationships ?? null;
  const esChunks = es?.documents ?? null;
  const qdrantChunks = qdrantSemantic?.points ?? null;

  const canCheckSync =
    !failed &&
    typeof chunks === "number" &&
    typeof esChunks === "number" &&
    typeof qdrantChunks === "number";
  const syncOk = canCheckSync && chunks === esChunks && chunks === qdrantChunks;
  const syncLabel = failed
    ? "Chưa kiểm tra"
    : !canCheckSync
      ? "Chưa đủ dữ liệu"
      : syncOk
        ? "Đồng bộ"
        : "Có chênh lệch";

  const series = analytics?.series ?? [];
  const labels = series.map((item) => bucketLabel(item.bucket, analytics?.bucket_unit ?? "hour"));

  const trafficOption = useMemo(() => {
    const trafficSeries: Array<{ name: string; data: number[]; color: string }> = [];
    const audience = trafficAudience;
    const pick = (total: number[], users: number[], guests: number[]) => {
      if (audience === "users") return users;
      if (audience === "guests") return guests;
      return total;
    };

    if (trafficView === "both" || trafficView === "questions") {
      trafficSeries.push({
        name: "Câu hỏi",
        data: pick(
          series.map((item) => item.questions),
          series.map((item) => item.questions_users),
          series.map((item) => item.questions_guests),
        ),
        color: COLORS.primary,
      });
    }
    if (trafficView === "both" || trafficView === "visits") {
      trafficSeries.push({
        name: "Lượt truy cập",
        data: pick(
          series.map((item) => item.visits),
          series.map((item) => item.visits_users),
          series.map((item) => item.visits_guests),
        ),
        color: COLORS.gold,
      });
    }
    if (trafficView === "visitors") {
      if (audience === "all") {
        trafficSeries.push(
          {
            name: "Tổng người truy cập",
            data: series.map((item) => item.unique_visitors),
            color: COLORS.green,
          },
          {
            name: "Người dùng",
            data: series.map((item) => item.unique_users),
            color: COLORS.blue,
          },
          {
            name: "Khách vãng lai",
            data: series.map((item) => item.unique_guests),
            color: COLORS.gold,
          },
        );
      } else {
        trafficSeries.push({
          name: audience === "users" ? "Người dùng" : "Khách vãng lai",
          data: series.map((item) =>
            audience === "users" ? item.unique_users : item.unique_guests,
          ),
          color: audience === "users" ? COLORS.blue : COLORS.gold,
        });
      }
    }
    if (trafficView === "both") {
      trafficSeries.push({
        name:
          audience === "users"
            ? "Người dùng truy cập"
            : audience === "guests"
              ? "Khách vãng lai truy cập"
              : "Tổng người truy cập",
        data: pick(
          series.map((item) => item.unique_visitors),
          series.map((item) => item.unique_users),
          series.map((item) => item.unique_guests),
        ),
        color: COLORS.blue,
      });
    }
    return lineOption(labels, trafficSeries);
  }, [labels, series, trafficAudience, trafficView]);

  const ttftOption = useMemo(() => {
    const hasTtft = series.some((item) => item.ttft_p50_ms !== null || item.ttft_p95_ms !== null);
    if (!hasTtft) return null;
    return lineOption(labels, [
      { name: "TTFT P50", data: series.map((item) => item.ttft_p50_ms), color: COLORS.gold },
      { name: "TTFT P95", data: series.map((item) => item.ttft_p95_ms), color: COLORS.red },
    ], false, msAxisLabel);
  }, [labels, series]);

  const latencyOption = useMemo(() => {
    const hasLatency = series.some((item) => item.p50_latency_ms !== null || item.p95_latency_ms !== null);
    if (!hasLatency) return null;
    return lineOption(labels, [
      { name: "P50", data: series.map((item) => item.p50_latency_ms), color: COLORS.blue },
      { name: "P95", data: series.map((item) => item.p95_latency_ms), color: COLORS.primary },
    ], false, msAxisLabel);
  }, [labels, series]);

  const sourceRows = useMemo(() => {
    const grouped = new Map<string, {
      source: string;
      count: number;
      errors: number;
      error_rate: number | null;
      p50_latency_ms: number | null;
      p95_latency_ms: number | null;
    }>();
    for (const item of analytics?.sources ?? []) {
      const source = canonicalSource(item.source);
      const existing = grouped.get(source);
      if (existing) {
        existing.count += item.count;
        existing.errors += item.errors;
        existing.error_rate = existing.count
          ? (existing.errors / existing.count) * 100
          : null;
      } else {
        grouped.set(source, {
          ...item,
          source,
          error_rate: item.error_rate,
        });
      }
    }
    const rows = [...grouped.values()];
    return ragSource === "all" ? rows : rows.filter((item) => item.source === ragSource);
  }, [analytics?.sources, ragSource]);

  const costSeries = analytics?.cost_series ?? [];
  const costLabels = costSeries.map((item) => bucketLabel(item.bucket, analytics?.bucket_unit ?? "hour"));
  const costOption = useMemo(
    () =>
      lineOption(costLabels, [
        { name: "Chi phí (USD)", data: costSeries.map((item) => item.cost_usd), color: COLORS.green },
      ]),
    [costLabels, costSeries],
  );

  const stageRows = useMemo(() => {
    const rows = analytics?.cost_by_stage ?? [];
    return costStage === "all" ? rows : rows.filter((item) => item.stage === costStage);
  }, [analytics?.cost_by_stage, costStage]);

  const stageOption = useMemo(
    () => barOption(stageRows.map((item) => item.stage), stageRows.map((item) => item.calls), "Số lần gọi", COLORS.gold),
    [stageRows],
  );

  const statusData = useMemo(() => {
    if (!statusCounts) return [];
    return (["answered", "clarify", "abstained", "error"] as const)
      .map((key) => ({
        name: STATUS_META[key].label,
        value: statusCounts[key],
        color: STATUS_META[key].color,
      }));
  }, [statusCounts]);
  const statusTotal = statusCounts?.total ?? 0;
  const statusKnown = statusData.reduce((sum, item) => sum + item.value, 0);
  const statusUnknown = Math.max(0, statusTotal - statusKnown);

  const recent = useMemo(() => {
    const rows = overview?.recent_activity ?? [];
    const filtered =
      recentStatus === "all" ? rows : rows.filter((item) => item.status === recentStatus);
    return filtered.slice(0, 10);
  }, [overview?.recent_activity, recentStatus]);

  const comparison = analytics?.comparison;
  const operationalAlerts = useMemo(() => {
    const items: Array<{ level: "info" | "warn" | "error"; text: string }> = [];
    if (costSummary?.status === "over") {
      items.push({ level: "error", text: "Chi phí AI đã vượt ngân sách tháng." });
    } else if (costSummary?.status === "warning") {
      items.push({ level: "warn", text: "Chi phí AI đã chạm 80% ngân sách tháng." });
    }
    if (canCheckSync && !syncOk) {
      items.push({ level: "warn", text: "Số chunk giữa PostgreSQL, Elasticsearch và Qdrant đang lệch." });
    }
    for (const alert of overview?.alerts ?? []) {
      items.push({ level: alert.level, text: `${alert.service}: ${alert.message}` });
    }
    return items;
  }, [canCheckSync, costSummary?.status, overview?.alerts, syncOk]);
  const serviceEntries = Object.entries(overview?.services ?? {});
  const activeVisitors = kpis?.active_visitors ?? 0;
  const period = analytics?.comparison?.current;
  const answeredRate = period?.answered_rate ?? kpis?.answered_rate ?? null;

  const customLabel = appliedCustom
    ? `${formatShortDate(appliedCustom.from)} – ${formatShortDate(appliedCustom.to)}`
    : "";
  const rangeLabel = hasCustom
    ? customLabel
    : RANGE_OPTIONS.find((item) => item.value === range)?.label ?? "";
  const windowSummary = overview?.window
    ? formatWindowSummary(
        overview.window.from,
        overview.window.to,
        range === "custom",
      )
    : rangeLabel;
  const liveLabel =
    liveStatus === "live"
      ? "Đang cập nhật trực tiếp"
      : liveStatus === "connecting" || liveStatus === "reconnecting"
        ? "Đang kết nối..."
        : "Mất kết nối";

  function handleRangeChange(next: RangeKey) {
    if (next === "custom") {
      if (range !== "custom") previousRangeRef.current = range;
      setRange("custom");
      setCustomFrom(appliedCustom?.from ?? daysAgo(7));
      setCustomTo(appliedCustom?.to ?? localToday());
      setCustomError("");
      setCustomOpen(true);
      return;
    }
    setRange(next);
    setAppliedCustom(null);
    setCustomOpen(false);
    setCustomError("");
  }

  function applyCustomRange() {
    if (!customFrom || !customTo) {
      setCustomError("Vui lòng chọn đủ ngày bắt đầu và kết thúc.");
      return;
    }
    if (customFrom > customTo) {
      setCustomError("Ngày bắt đầu phải nhỏ hơn hoặc bằng ngày kết thúc.");
      return;
    }
    if (customTo > localToday()) {
      setCustomError("Không được chọn ngày trong tương lai.");
      return;
    }
    const start = new Date(`${customFrom}T00:00:00`);
    const end = new Date(`${customTo}T00:00:00`);
    const days = Math.floor((end.getTime() - start.getTime()) / 86_400_000) + 1;
    if (days > MAX_CUSTOM_DAYS) {
      setCustomError(`Khoảng tùy chỉnh tối đa ${MAX_CUSTOM_DAYS} ngày.`);
      return;
    }
    setCustomError("");
    setAppliedCustom({ from: customFrom, to: customTo });
    setCustomOpen(false);
    setRange("custom");
  }

  function cancelCustomRange() {
    setCustomOpen(false);
    setCustomError("");
    setRange(previousRangeRef.current);
  }

  return (
    <>
      <div className="mb-5 flex flex-col gap-4 xl:flex-row xl:items-end xl:justify-between">
        <div>
          <p className="text-xs font-bold uppercase tracking-wide text-primary">Tổng quan hệ thống</p>
          <h1 className="mt-1 text-2xl font-bold tracking-tight text-text-primary">
            Theo dõi hoạt động người dùng, hiệu suất chatbot, chi phí AI và tình trạng hạ tầng dữ liệu.
          </h1>
          <p className="mt-1 max-w-3xl text-sm leading-6 text-text-secondary">
            Các con số tổng hợp về hệ thống, người dùng, chi phí và dữ liệu.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <span className="inline-flex items-center gap-1.5 rounded-full border border-border-color bg-card-surface px-2.5 py-1 text-xs font-semibold text-text-secondary">
            <span className={`size-2 rounded-full ${liveStatus === "live" ? "bg-[#2E7D4F]" : liveStatus === "closed" ? "bg-danger" : "bg-[#D4A23A]"}`} />
            {liveLabel}
          </span>
          <div className="flex items-center gap-1 rounded-lg border border-border-color bg-card-surface px-2">
            <span className="material-symbols-outlined text-[18px] text-text-secondary">schedule</span>
            <select
              value={range}
              onChange={(event) => handleRangeChange(event.target.value as RangeKey)}
              aria-label="Khoảng thời gian chung"
              className="max-w-[280px] bg-transparent py-2 text-sm font-semibold text-text-primary outline-none"
            >
              {RANGE_OPTIONS.map((item) => (
                <option key={item.value} value={item.value}>
                  {item.value === "custom" && appliedCustom
                    ? `Tùy chỉnh: ${customLabel}`
                    : item.label}
                </option>
              ))}
            </select>
          </div>
          <button
            type="button"
            onClick={() => void loadData()}
            disabled={refreshing}
            className="rounded-lg border border-border-color bg-card-surface px-3 py-2 text-sm font-semibold text-text-secondary hover:border-primary hover:text-primary disabled:cursor-wait disabled:opacity-60"
          >
            {refreshing ? "Đang tải…" : "Làm mới"}
          </button>
        </div>
      </div>

      {customOpen && range === "custom" ? (
        <div className="mb-4 rounded-xl border border-border-color bg-card-surface p-3">
          <div className="flex flex-wrap items-end gap-3">
            <label className="flex flex-col gap-1 text-xs font-semibold text-text-secondary">
              Từ ngày
              <input
                type="date"
                value={customFrom}
                max={customTo || localToday()}
                onChange={(event) => setCustomFrom(event.target.value)}
                className="rounded-lg border border-border-color bg-main-bg px-3 py-2 text-sm text-text-primary outline-none focus:border-primary"
              />
            </label>
            <label className="flex flex-col gap-1 text-xs font-semibold text-text-secondary">
              Đến ngày
              <input
                type="date"
                value={customTo}
                min={customFrom}
                max={localToday()}
                onChange={(event) => setCustomTo(event.target.value)}
                className="rounded-lg border border-border-color bg-main-bg px-3 py-2 text-sm text-text-primary outline-none focus:border-primary"
              />
            </label>
            <button type="button" onClick={applyCustomRange} className="rounded-lg bg-primary px-3 py-2 text-sm font-bold text-white hover:bg-primary-hover">
              Áp dụng
            </button>
            <button type="button" onClick={cancelCustomRange} className="rounded-lg border border-border-color px-3 py-2 text-sm font-semibold text-text-secondary hover:bg-secondary-surface">
              Hủy
            </button>
          </div>
          {customError ? <p className="mt-2 text-xs font-semibold text-danger">{customError}</p> : null}
        </div>
      ) : null}

      <div className="mb-4 flex flex-col gap-1 rounded-lg border border-border-color bg-card-surface px-3 py-2 text-xs text-text-secondary">
        <span>
          Khoảng thời gian:{" "}
          <strong className="text-text-primary">
            {range === "custom" && !hasCustom ? "Chưa áp dụng" : windowSummary}
          </strong>
        </span>
        <span>
          Cập nhật lần cuối:{" "}
          <strong className="text-text-primary">
            {updatedAt ? updatedAt.toLocaleTimeString("vi-VN") : "đang tải"}
          </strong>
        </span>
      </div>

      {failed ? (
        <div className="mb-4 rounded-xl border border-danger/30 bg-danger-surface px-4 py-3 text-sm text-danger">
          Không tải được dữ liệu dashboard. Kiểm tra backend hoặc phiên đăng nhập.
        </div>
      ) : null}

      {operationalAlerts.length ? (
        <div className="mb-4 space-y-2">
          {operationalAlerts.map((alert, index) => (
            <div
              key={`${alert.text}-${index}`}
              className={`rounded-xl border px-4 py-2.5 text-sm ${
                alert.level === "error"
                  ? "border-danger/30 bg-danger-surface text-danger"
                  : alert.level === "warn"
                    ? "border-[#E7C66D] bg-[#FFF3D6] text-[#7A4B00]"
                    : "border-[#B6CDE6] bg-[#E7F0FA] text-[#1E4F80]"
              }`}
            >
              {alert.text}
            </div>
          ))}
        </div>
      ) : null}

      <div className="space-y-4">
        <DashboardSection
          id="overview"
          number="01"
          title="Tổng quan hệ thống"
          description="Các chỉ số hoạt động và hiệu suất chính trong khoảng thời gian được chọn."
        >
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-7">
            <KpiCard label="Người dùng đang truy cập" value={formatNumber(activeVisitors)}/>
            <KpiCard
              label="Tài khoản người dùng"
              value={formatNumber(usersTotal)}
              note={`Người dùng: ${formatNumber(usersClient)} · Quản trị: ${formatNumber(usersAdmin)}`}
            />
            <KpiCard label="Phiên hội thoại trong kỳ" value={formatNumber(period?.sessions)}/>
            <KpiCard label="Câu hỏi trong kỳ" value={formatNumber(period?.questions)}/>
            <KpiCard label="Tỷ lệ trả lời trong kỳ" value={formatPercent(period?.answered_rate)}/>
            <KpiCard label="Độ trễ P95 trong kỳ" value={formatMs(period?.p95_latency_ms)}/>
            <KpiCard label="Chi phí AI trong kỳ" value={formatUsd(period?.cost_usd)} />
          </div>
        </DashboardSection>

        <DashboardSection id="traffic" number="02" title="Người dùng và lưu lượng truy cập" description="Theo dõi số lượng người truy cập, lượt truy cập và câu hỏi theo thời gian.">
          <div className="mb-3 grid gap-2 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-6">
            <div className="rounded-lg border border-border-color/70 bg-secondary-surface/40 p-3">
              <p className="text-[11px] font-bold uppercase tracking-wide text-text-secondary">Người dùng truy cập</p>
              <p className="mt-1 text-xl font-bold">{formatNumber(analytics?.unique_users)}</p>
              <DeltaBadge
                value={comparison?.unique_users_delta ?? null}
                current={comparison?.current.unique_users}
                previous={comparison?.previous.unique_users}
              />
            </div>
            <div className="rounded-lg border border-border-color/70 bg-secondary-surface/40 p-3">
              <p className="text-[11px] font-bold uppercase tracking-wide text-text-secondary">Khách vãng lai truy cập</p>
              <p className="mt-1 text-xl font-bold">{formatNumber(analytics?.unique_guests)}</p>
              <DeltaBadge
                value={comparison?.unique_guests_delta ?? null}
                current={comparison?.current.unique_guests}
                previous={comparison?.previous.unique_guests}
              />
            </div>
            <div className="rounded-lg border border-border-color/70 bg-secondary-surface/40 p-3">
              <p className="text-[11px] font-bold uppercase tracking-wide text-text-secondary">Tổng người truy cập</p>
              <p className="mt-1 text-xl font-bold">{formatNumber(analytics?.unique_visitors)}</p>
              <DeltaBadge
                value={comparison?.unique_visitors_delta ?? null}
                current={comparison?.current.unique_visitors}
                previous={comparison?.previous.unique_visitors}
              />
            </div>
            <div className="rounded-lg border border-border-color/70 bg-secondary-surface/40 p-3">
              <p className="text-[11px] font-bold uppercase tracking-wide text-text-secondary">Lượt truy cập</p>
              <p className="mt-1 text-xl font-bold">{formatNumber(comparison?.current.visits)}</p>
              <DeltaBadge
                value={comparison?.visits_delta ?? null}
                current={comparison?.current.visits}
                previous={comparison?.previous.visits}
              />
            </div>
            <div className="rounded-lg border border-border-color/70 bg-secondary-surface/40 p-3">
              <p className="text-[11px] font-bold uppercase tracking-wide text-text-secondary">Số Câu hỏi</p>
              <p className="mt-1 text-xl font-bold">{formatNumber(comparison?.current.questions)}</p>
              <DeltaBadge
                value={comparison?.questions_delta ?? null}
                current={comparison?.current.questions}
                previous={comparison?.previous.questions}
              />
            </div>
            <div className="rounded-lg border border-border-color/70 bg-secondary-surface/40 p-3">
              <p className="text-[11px] font-bold uppercase tracking-wide text-text-secondary">Câu hỏi / phiên</p>
              <p className="mt-1 text-xl font-bold">{formatNumber(analytics?.questions_per_session)}</p>
              <span className="text-[11px] text-text-secondary">Trung bình số câu hỏi trong một phiên hội thoại</span>
            </div>
          </div>
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap gap-2 text-xs text-text-secondary">
              <span className="rounded-full bg-secondary-surface px-2.5 py-1">Người dùng đang hoạt động: <strong>{formatNumber(kpis?.active_users)}</strong></span>
              <span className="rounded-full bg-secondary-surface px-2.5 py-1">Khách vãng lai đang hoạt động: <strong>{formatNumber(kpis?.active_guests)}</strong></span>
            </div>
            <div className="flex flex-wrap items-center gap-3">
              <label className="flex items-center gap-2 text-xs font-semibold text-text-secondary">
                Hiển thị
                <select value={trafficView} onChange={(event) => setTrafficView(event.target.value as TrafficMetric)} className="rounded-md border border-border-color bg-card-surface px-2 py-1.5 text-xs font-semibold text-text-primary">
                  <option value="both">Tổng hợp</option>
                  <option value="questions">Câu hỏi</option>
                  <option value="visits">Lượt truy cập</option>
                  <option value="visitors">Người truy cập</option>
                </select>
              </label>
              <label className="flex items-center gap-2 text-xs font-semibold text-text-secondary">
                Đối tượng
                <select value={trafficAudience} onChange={(event) => setTrafficAudience(event.target.value as TrafficAudience)} className="rounded-md border border-border-color bg-card-surface px-2 py-1.5 text-xs font-semibold text-text-primary">
                  <option value="all">Tất cả</option>
                  <option value="users">Người dùng</option>
                  <option value="guests">Khách vãng lai</option>
                </select>
              </label>
            </div>
          </div>
          <Panel title="Lưu lượng hoạt động theo thời gian" description="Số lượng câu hỏi, lượt truy cập và người truy cập theo từng khoảng thời gian.">
            {series.length ? <DashboardChart option={trafficOption} height={300} label="Biểu đồ lưu lượng câu hỏi, lượt truy cập và người truy cập" /> : <EmptyState>Chưa có dữ liệu trong cửa sổ này.</EmptyState>}
          </Panel>
          <div className="mt-3 grid gap-3 lg:grid-cols-[1.35fr_0.65fr]">
            <Panel title="Thủ tục được tra cứu nhiều nhất" description="Các thủ tục hành chính được người dùng quan tâm nhiều nhất trong kỳ.">
              {analytics?.top_procedures?.length ? (
                <div className="overflow-x-auto">
                  <table className="w-full min-w-[420px] text-left text-sm">
                    <thead className="border-b border-border-color text-xs uppercase tracking-wide text-text-secondary">
                      <tr><th className="px-2 py-2">Mã</th><th className="px-2 py-2">Thủ tục</th><th className="px-2 py-2 text-right">Lượt</th></tr>
                    </thead>
                    <tbody className="divide-y divide-border-color/60">
                      {analytics.top_procedures.map((item) => (
                        <tr key={`${item.procedure_code}-${item.procedure_name}`}>
                          <td className="px-2 py-2 font-mono text-xs text-text-secondary">{item.procedure_code}</td>
                          <td className="px-2 py-2">{item.procedure_name || "-"}</td>
                          <td className="px-2 py-2 text-right font-semibold">{formatNumber(item.count)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : <EmptyState>Chưa có thủ tục được ghi nhận.</EmptyState>}
            </Panel>
            <Panel title="So sánh với kỳ trước" description="Đối chiếu các chỉ số với khoảng thời gian liền trước có cùng độ dài.">
              <div className="overflow-x-auto">
                <table className="w-full min-w-[420px] text-left text-sm">
                  <thead className="border-b border-border-color text-[11px] uppercase tracking-wide text-text-secondary">
                    <tr>
                      <th className="pb-2 pr-2 font-semibold">Chỉ số</th>
                      <th className="px-2 pb-2 text-right font-semibold">Kỳ trước</th>
                      <th className="px-2 pb-2 text-right font-semibold">Kỳ này</th>
                      <th className="pb-2 pl-2 text-right font-semibold">Thay đổi</th>
                    </tr>
                  </thead>
                  <tbody>
                    <CompareRow label="Người dùng truy cập" current={comparison?.current.unique_users ?? null} previous={comparison?.previous.unique_users ?? null} delta={comparison?.unique_users_delta ?? null} />
                    <CompareRow label="Khách vãng lai truy cập" current={comparison?.current.unique_guests ?? null} previous={comparison?.previous.unique_guests ?? null} delta={comparison?.unique_guests_delta ?? null} />
                    <CompareRow label="Tổng người truy cập" current={comparison?.current.unique_visitors ?? null} previous={comparison?.previous.unique_visitors ?? null} delta={comparison?.unique_visitors_delta ?? null} />
                    <CompareRow label="Lượt truy cập" current={comparison?.current.visits ?? null} previous={comparison?.previous.visits ?? null} delta={comparison?.visits_delta ?? null} />
                    <CompareRow label="Số câu hỏi" current={comparison?.current.questions ?? null} previous={comparison?.previous.questions ?? null} delta={comparison?.questions_delta ?? null} />
                    <CompareRow label="Phiên hội thoại" current={comparison?.current.sessions ?? null} previous={comparison?.previous.sessions ?? null} delta={comparison?.sessions_delta ?? null} />
                  </tbody>
                </table>
              </div>
            </Panel>
          </div>
        </DashboardSection>

        <DashboardSection id="quality" number="03" title="Chất lượng hội thoại" description="Theo dõi kết quả xử lý câu hỏi và chất lượng phản hồi của chatbot.">
          <div className="grid gap-3 lg:grid-cols-[1.35fr_0.65fr]">
            <Panel title="Phân bố kết quả phản hồi" description="Theo trạng thái xử lý.">
              <div className="flex items-start justify-between gap-3">
                <div>
                  <p className="text-sm font-semibold text-text-secondary">Trả lời thành công</p>
                  <p className="mt-1 text-4xl font-bold tracking-tight text-[#2E7D4F]">{formatPercent(answeredRate)}</p>
                </div>
                <div className="text-right">
                  <p className="text-[11px] uppercase tracking-wide text-text-secondary">Tổng phản hồi</p>
                  <p className="mt-1 text-2xl font-bold">{formatNumber(statusTotal)}</p>
                </div>
              </div>
              <div className="mt-4 flex h-3 overflow-hidden rounded-full bg-secondary-surface">
                {statusTotal === 0 ? (
                  <div className="h-full w-full bg-border-color" />
                ) : (
                  <>
                    {statusData.map((item) => (
                      <div
                        key={item.name}
                        style={{
                          width: `${(item.value / statusTotal) * 100}%`,
                          backgroundColor: item.color,
                        }}
                        title={`${item.name}: ${item.value} (${formatPercent((item.value / statusTotal) * 100)})`}
                      />
                    ))}
                    {statusUnknown > 0 ? (
                      <div
                        className="bg-border-strong"
                        style={{ width: `${(statusUnknown / statusTotal) * 100}%` }}
                        title={`Chưa xác định: ${statusUnknown}`}
                      />
                    ) : null}
                  </>
                )}
              </div>
              <div className="mt-4 space-y-2">
                {statusData.map((item) => (
                  <div key={item.name} className="flex items-center justify-between text-sm">
                    <span className="flex items-center gap-2 text-text-secondary">
                      <span className="size-2 rounded-full" style={{ backgroundColor: item.color }} />
                      {item.name}
                    </span>
                    <span className="tabular-nums text-text-secondary">
                      {formatNumber(item.value)} ({formatPercent(statusTotal ? (item.value / statusTotal) * 100 : 0)})
                    </span>
                  </div>
                ))}
              </div>
            </Panel>
            <Panel title="Tổng hợp kết quả" description="Thống kê theo trạng thái phản hồi">
              <div className="space-y-2.5 pt-1">
                <div className="flex items-center justify-between border-b border-border-color/70 pb-2 text-sm">
                  <span className="text-text-secondary">Tổng số câu trả lời của chatbot</span>
                  <strong>{formatNumber(statusTotal)}</strong>
                </div>
                {statusData.map((item) => (
                  <div key={item.name} className="flex items-center justify-between border-b border-border-color/50 pb-2 text-sm last:border-0">
                    <span className="flex items-center gap-2 text-text-secondary">
                      <span className="size-2 rounded-full" style={{ backgroundColor: item.color }} />
                      {item.name}
                    </span>
                    <strong className="tabular-nums">{formatNumber(item.value)}</strong>
                  </div>
                ))}
                <div className="flex items-center justify-between pt-1 text-sm">
                  <span className="text-text-secondary">Tỷ lệ thành công</span>
                  <strong className="text-[#2E7D4F]">{formatPercent(answeredRate)}</strong>
                </div>
              </div>
            </Panel>
          </div>
        </DashboardSection>

        <DashboardSection id="rag" number="04" title="Hiệu năng RAG" description="Độ trễ P50/P95, TTFT và chất lượng theo nguồn trả lời.">
          <div className="grid gap-3 lg:grid-cols-2">
            <Panel title="Độ trễ xử lý theo thời gian" description="P50/P95 theo thời gian; khoảng trống không nối đường.">
              {latencyOption ? <DashboardChart option={latencyOption} height={280} label="Biểu đồ độ trễ P50 và P95" /> : <EmptyState>Chưa có dữ liệu độ trễ.</EmptyState>}
            </Panel>
            <Panel title="Thời gian phản hồi token đầu tiên (TTFT)" description="TTFT P50/P95 theo thời gian; khoảng trống không nối.">
              {ttftOption ? <DashboardChart option={ttftOption} height={280} label="Biểu đồ TTFT P50 và P95" /> : <EmptyState>Chưa có dữ liệu TTFT.</EmptyState>}
            </Panel>
          </div>
          <div className="mt-3">
            <Panel title="Thống kê theo nguồn trả lời" description="Số lượt phản hồi, lỗi và độ trễ theo từng nguồn dữ liệu.">
              <div className="mb-2 flex justify-end">
                <label className="flex items-center gap-2 text-xs font-semibold text-text-secondary">
                  Lọc nguồn
                  <select value={ragSource} onChange={(event) => setRagSource(event.target.value)} className="rounded-md border border-border-color bg-card-surface px-2 py-1.5 text-xs font-semibold text-text-primary">
                    <option value="all">Tất cả</option>
                    {SOURCE_OPTIONS.map((item) => (
                      <option key={item.value} value={item.value}>{item.label}</option>
                    ))}
                  </select>
                </label>
              </div>
              {sourceRows.length ? (
                <div className="overflow-x-auto">
                  <table className="w-full min-w-[700px] text-left text-sm">
                    <thead className="border-b border-border-color text-xs uppercase tracking-wide text-text-secondary">
                      <tr>
                        <th className="px-2 py-2">Nguồn</th>
                        <th className="px-2 py-2 text-right">Lượt phản hồi</th>
                        <th className="px-2 py-2 text-right">Số Lỗi</th>
                        <th className="px-2 py-2 text-right">Tỷ lệ lỗi</th>
                        <th className="px-2 py-2 text-right">P50</th>
                        <th className="px-2 py-2 text-right">P95</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border-color/60">
                      {sourceRows.map((item) => (
                        <tr key={item.source}>
                          <td className="px-2 py-2 font-semibold">{sourceLabel(item.source)}</td>
                          <td className="px-2 py-2 text-right">{formatNumber(item.count)}</td>
                          <td className="px-2 py-2 text-right">{formatNumber(item.errors)}</td>
                          <td className="px-2 py-2 text-right">{formatPercent(item.error_rate)}</td>
                          <td className="px-2 py-2 text-right text-text-secondary">{formatMs(item.p50_latency_ms)}</td>
                          <td className="px-2 py-2 text-right text-text-secondary">{formatMs(item.p95_latency_ms)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : <EmptyState>Chưa có nguồn trả lời.</EmptyState>}
            </Panel>
          </div>
        </DashboardSection>

        <DashboardSection id="cost" number="05" title="AI và chi phí" description="Ngân sách tháng, dự báo, chi phí theo model và stage.">
          <div className="mb-3 grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
            <Panel title="Chi phí đã sử dụng" description="Trong tháng này">
              <p className="text-2xl font-bold">{formatUsd(costSummary?.spent_usd)}</p>
              <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-secondary-surface">
                <div className="h-full rounded-full bg-primary" style={{ width: `${Math.min(100, Math.max(0, costSummary?.percent ?? 0))}%` }} />
              </div>
              <p className="mt-1 text-xs text-text-secondary">{formatPercent(costSummary?.percent)} ngân sách tháng</p>
            </Panel>
            <Panel title="Ngân sách còn lại" description={`Ngân sách tháng: ${formatUsd(costSummary?.budget_usd)}`}>
              <p className="text-2xl font-bold">{formatUsd(costSummary?.remaining_usd)}</p>
              <p className="mt-1 text-xs text-text-secondary">Dự báo cuối tháng: {formatUsd(costSummary?.forecast_usd)}</p>
            </Panel>
            <Panel title="Chi phí trung bình / câu trả lời" description="Trong tháng này">
              <p className="text-2xl font-bold">{formatUsd(costSummary?.cost_per_answer_usd)}</p>
              <p className="mt-1 text-xs text-text-secondary">Cache hit: {formatPercent(costSummary?.cache_hit_rate)}</p>
            </Panel>
            <Panel title="Chi phí hôm nay" description="Tính từ đầu ngày">
              <p className="text-2xl font-bold">{formatUsd(costSummary?.today_usd ?? kpis?.cost_today_usd)}</p>
              <p className="mt-1 text-xs text-text-secondary">{formatNumber(costSummary?.today_calls)} lượt gọi</p>
            </Panel>
          </div>
          <div className="grid gap-3 lg:grid-cols-2">
            <Panel title="Chi phí AI theo thời gian" description="Theo dõi biến động chi phí sử dụng các mô hình AI trong khoảng thời gian được chọn.">
              {costSeries.length ? <DashboardChart option={costOption} height={280} label="Biểu đồ chi phí AI theo thời gian" /> : <EmptyState>Chưa có dữ liệu usage.</EmptyState>}
            </Panel>
            <Panel title="Lượt xử lý theo giai đoạn" description="Thống kê số lượt xử lý tại từng giai đoạn trong quy trình hệ thống.">
              <div className="mb-2 flex justify-end">
                <label className="flex items-center gap-2 text-xs font-semibold text-text-secondary">
                  Lọc stage
                  <select value={costStage} onChange={(event) => setCostStage(event.target.value)} className="rounded-md border border-border-color bg-card-surface px-2 py-1.5 text-xs font-semibold text-text-primary">
                    <option value="all">Tất cả</option>
                    {(analytics?.cost_by_stage ?? []).map((item) => <option key={item.stage} value={item.stage}>{item.stage}</option>)}
                  </select>
                </label>
              </div>
              {stageRows.length ? <DashboardChart option={stageOption} height={235} label="Biểu đồ số lần gọi theo stage" /> : <EmptyState>Chưa có usage theo stage.</EmptyState>}
            </Panel>
          </div>
          <div className="mt-3">
            <Panel title="Chi phí theo mô hình AI" description="Thống kê số lượt gọi, lượng token sử dụng và chi phí phát sinh của từng mô hình AI trong tháng.">
              {costSummary?.by_model?.length ? (
                <div className="overflow-x-auto">
                  <table className="w-full min-w-[620px] text-left text-sm">
                    <thead className="border-b border-border-color text-xs uppercase tracking-wide text-text-secondary">
                      <tr>
                        <th className="px-2 py-2">Mô hình AI</th>
                        <th className="px-2 py-2">Nhà cung cấp</th>
                        <th className="px-2 py-2 text-right">Số Lượt gọi</th>
                        <th className="px-2 py-2 text-right">Token đầu vào</th>
                        <th className="px-2 py-2 text-right">Token đầu ra</th>
                        <th className="px-2 py-2 text-right">Tổng Chi phí</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border-color/60">
                      {costSummary.by_model.map((item) => (
                        <tr key={item.model}>
                          <td className="px-2 py-2 font-semibold">{item.model}</td>
                          <td className="px-2 py-2 text-text-secondary">{item.provider || "-"}</td>
                          <td className="px-2 py-2 text-right">{formatNumber(item.calls)}</td>
                          <td className="px-2 py-2 text-right text-text-secondary">{formatNumber(item.input_tokens)}</td>
                          <td className="px-2 py-2 text-right text-text-secondary">{formatNumber(item.output_tokens)}</td>
                          <td className="px-2 py-2 text-right font-semibold">{formatUsd(item.cost_usd)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : <EmptyState>Chưa có dữ liệu model.</EmptyState>}
            </Panel>
          </div>
        </DashboardSection>

        <DashboardSection id="data" number="06" title="Trạng thái đồng bộ dữ liệu." description="Theo dõi số lượng dữ liệu được lưu trữ và đồng bộ giữa các hệ thống.">
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
            <Panel title="Thủ tục hành chính" description="PostgreSQL"><p className="text-2xl font-bold">{formatNumber(procedures)}</p></Panel>
            <Panel title="Số lượng Chunks" description="PostgreSQL"><p className="text-2xl font-bold">{formatNumber(chunks)}</p></Panel>
            <Panel title="Câu hỏi thường gặp (FAQ)" description="PostgreSQL"><p className="text-2xl font-bold">{formatNumber(faq)}</p></Panel>
          </div>
          <div className="mt-3 grid gap-3 lg:grid-cols-2">
            <Panel title="Trạng thái đồng bộ dữ liệu" description="Theo dõi dữ liệu giữa các hệ thống lưu trữ.">
              <div className="mb-3 flex items-center justify-between">
                <span className="text-sm text-text-secondary">Trạng thái</span>
                <Badge tone={syncOk ? "ok" : canCheckSync ? "bad" : "warn"}>{syncLabel}</Badge>
              </div>
              <div className="space-y-2 text-sm">
                <div className="flex justify-between border-b border-border-color/60 pb-2"><span className="text-text-secondary">PostgreSQL</span><strong>{formatNumber(chunks)} chunks</strong></div>
                <div className="flex justify-between border-b border-border-color/60 pb-2"><span className="text-text-secondary">Elasticsearch</span><strong className={esChunks === chunks ? "" : "text-danger"}>{formatNumber(esChunks)} chunks</strong></div>
                <div className="flex justify-between"><span className="text-text-secondary">Qdrant</span><strong className={qdrantChunks === chunks ? "" : "text-danger"}>{formatNumber(qdrantChunks)} vector</strong></div>
              </div>
              <div className="mt-3 flex justify-between border-t border-border-color/60 pt-2 text-sm">
                <span className="text-text-secondary">Neo4j</span>
                <strong>{formatNumber(nodes)} nút / {formatNumber(relationships)} quan hệ</strong>
              </div>
            </Panel>
            <Panel title="Trạng thái hoạt động của dịch vụ" description="Tình trạng kết nối và thời gian phản hồi.">
              <div className="space-y-2">
                {serviceEntries.length ? serviceEntries.map(([name, item]) => (
                  <div key={name} className="flex items-center justify-between gap-2 border-b border-border-color/50 pb-2 text-sm last:border-0">
                    <span className="flex items-center gap-2 capitalize text-text-secondary"><StatusDot status={item.status} />{name}</span>
                    <span className="flex items-center gap-2">
                      {item.latency_ms !== null ? <span className="text-xs text-text-secondary">{item.latency_ms.toFixed(0)} ms</span> : null}
                      <HealthBadge status={item.status} />
                    </span>
                  </div>
                )) : <EmptyState>Chưa có health check.</EmptyState>}
              </div>
            </Panel>
          </div>
        </DashboardSection>

        <DashboardSection id="recent" number="07" title="Hoạt động gần đây" description="Theo dõi các lượt xử lý gần nhất của chatbot, bao gồm trạng thái, nguồn truy xuất và thời gian phản hồi.">
          <div className="mb-3 flex flex-wrap items-end justify-between gap-2">
            <label className="flex items-center gap-2 text-xs font-semibold text-text-secondary">
              Lọc trạng thái
              <select value={recentStatus} onChange={(event) => setRecentStatus(event.target.value)} className="rounded-md border border-border-color bg-card-surface px-2 py-1.5 text-xs font-semibold text-text-primary">
                <option value="all">Tất cả</option>
                {Object.entries(STATUS_META).map(([key, meta]) => <option key={key} value={key}>{meta.label}</option>)}
              </select>
            </label>
            <Link to="/admin/conversations" className="inline-flex items-center gap-1 text-xs font-semibold text-primary hover:underline">
              Xem tất cả
              <span className="material-symbols-outlined text-[16px]">arrow_forward</span>
            </Link>
          </div>
          {recent.length ? (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[680px] text-left text-sm">
                <thead className="border-b border-border-color text-xs uppercase tracking-wide text-text-secondary">
                  <tr>
                    <th className="px-3 py-2 font-semibold">Thời gian</th>
                    <th className="px-3 py-2 font-semibold">Trạng thái</th>
                    <th className="px-3 py-2 font-semibold">Nguồn truy xuất</th>
                    <th className="px-3 py-2 text-right font-semibold">Thời gian phản hồi</th>
                    <th className="px-3 py-2 font-semibold">Thủ tục liên quan</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border-color/60">
                  {recent.map((item, index) => (
                    <tr key={`${item.occurred_at}-${index}`} className="hover:bg-secondary-surface/40">
                      <td className="whitespace-nowrap px-3 py-2 text-text-secondary" title={formatDateTimeFull(item.occurred_at)}>
                        {formatDateTime(item.occurred_at)}
                      </td>
                      <td className="px-3 py-2"><Badge tone={statusTone(item.status)}>{statusLabel(item.status)}</Badge></td>
                      <td className="px-3 py-2 text-text-secondary">{sourceLabel(item.source)}</td>
                      <td className="px-3 py-2 text-right tabular-nums text-text-secondary">{formatMs(item.latency_ms)}</td>
                      <td className="px-3 py-2 font-mono text-xs text-text-secondary" title="Mã thủ tục">{item.procedure_code || "-"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : <EmptyState>Chưa có hoạt động phù hợp bộ lọc.</EmptyState>}
        </DashboardSection>
      </div>

      <button
        type="button"
        onClick={() => window.scrollTo({ top: 0, behavior: "smooth" })}
        className="fixed bottom-5 right-5 z-40 inline-flex items-center gap-1.5 rounded-full border border-border-color bg-card-surface px-3 py-2 text-xs font-semibold text-text-secondary shadow-lg hover:border-primary hover:text-primary"
        aria-label="Về đầu trang"
      >
        <span className="material-symbols-outlined text-[18px]">arrow_upward</span>
        Đầu trang
      </button>
    </>
  );
}
