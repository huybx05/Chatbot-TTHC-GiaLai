import {
  Component,
  lazy,
  Suspense,
  useEffect,
  useRef,
  useState,
  type ErrorInfo,
  type ReactNode,
} from "react";
import type { EChartsCoreOption } from "echarts/core";

const Chart = lazy(() =>
  import("./DashboardChart").then((module) => ({ default: module.DashboardChart })),
);

type ChartProps = {
  option: EChartsCoreOption;
  height?: number;
  label: string;
};

class ChartBoundary extends Component<
  { children: ReactNode },
  { failed: boolean }
> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.warn("Dashboard chart failed to load", error, info);
  }

  render() {
    if (this.state.failed) {
      return (
        <div className="flex min-h-40 items-center justify-center rounded-lg border border-dashed border-border-color bg-secondary-surface/30 px-4 text-center text-sm text-text-secondary">
          Không tải được biểu đồ. Các số liệu khác vẫn hoạt động.
        </div>
      );
    }
    return this.props.children;
  }
}

/**
 * Chỉ tải ECharts khi panel chart gần vào viewport.
 *
 * Một module ECharts dùng chung cho tất cả chart; React.lazy chỉ tải một lần.
 */
export function LazyDashboardChart({
  option,
  height = 280,
  label,
}: ChartProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [visible, setVisible] = useState(false);

  useEffect(() => {
    const element = containerRef.current;
    if (!element) return;

    if (typeof IntersectionObserver === "undefined") {
      setVisible(true);
      return;
    }

    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          setVisible(true);
          observer.disconnect();
        }
      },
      { rootMargin: "320px 0px" },
    );
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  return (
    <div ref={containerRef} style={{ minHeight: height }}>
      {visible ? (
        <ChartBoundary>
          <Suspense
            fallback={
              <div
                style={{ height }}
                className="flex items-center justify-center rounded-lg bg-secondary-surface/30 text-xs font-semibold text-text-secondary"
              >
                Đang tải biểu đồ…
              </div>
            }
          >
            <Chart option={option} height={height} label={label} />
          </Suspense>
        </ChartBoundary>
      ) : (
        <div
          style={{ height }}
          className="flex items-center justify-center rounded-lg bg-secondary-surface/30 text-xs font-semibold text-text-secondary"
          aria-hidden="true"
        >
          Biểu đồ sẽ tải khi cuộn tới
        </div>
      )}
    </div>
  );
}
