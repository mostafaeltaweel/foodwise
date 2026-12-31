import { Component, type ErrorInfo, type ReactNode } from "react";
import { api } from "../lib/api";

let lastReportAt = 0;
const MIN_REPORT_GAP_MS = 4000;

function safeReportClientError(payload: {
  endpoint_or_path: string;
  message: string;
  severity?: "warning" | "error" | "critical";
  error_code?: string;
  stack_excerpt?: string;
}) {
  const now = Date.now();
  if (now - lastReportAt < MIN_REPORT_GAP_MS) return;
  lastReportAt = now;
  void api.reportClientError(payload).catch(() => {
    // Telemetry must never surface a secondary error to users
  });
}

let listenersInstalled = false;
export function installGlobalErrorReporting(isEnabled: () => boolean) {
  if (listenersInstalled || typeof window === "undefined") return;
  listenersInstalled = true;
  window.addEventListener("error", (ev) => {
    if (!isEnabled()) return;
    if (!ev.message || ev.message === "Script error.") return;
    safeReportClientError({
      endpoint_or_path: window.location.pathname || "/",
      message: ev.message,
      severity: "error",
      error_code: "window.error",
      stack_excerpt: ev.error?.stack ? String(ev.error.stack).slice(0, 800) : undefined,
    });
  });
  window.addEventListener("unhandledrejection", (ev) => {
    if (!isEnabled()) return;
    const reason = ev.reason;
    const msg =
      reason instanceof Error
        ? reason.message
        : typeof reason === "string"
          ? reason
          : "Unhandled promise rejection";
    if (!msg || msg.toLowerCase().includes("abort")) return;
    safeReportClientError({
      endpoint_or_path: window.location.pathname || "/",
      message: msg,
      severity: "warning",
      error_code: "unhandledrejection",
      stack_excerpt: reason instanceof Error && reason.stack ? reason.stack.slice(0, 800) : undefined,
    });
  });
}

interface Props {
  children: ReactNode;
}
interface State {
  hasError: boolean;
}

export class ErrorBoundary extends Component<Props, State> {
  state: State = { hasError: false };

  static getDerivedStateFromError(): State {
    return { hasError: true };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    safeReportClientError({
      endpoint_or_path: typeof window !== "undefined" ? window.location.pathname : "/",
      message: error.message || "React render error",
      severity: "critical",
      error_code: "ReactErrorBoundary",
      stack_excerpt: `${error.stack ?? ""}\n${info.componentStack ?? ""}`.slice(0, 1000),
    });
  }

  render() {
    if (this.state.hasError) {
      return (
        <div className="mx-auto flex min-h-screen max-w-md flex-col items-center justify-center gap-4 px-6 text-center">
          <div className="rounded-3xl border border-danger/25 bg-white p-7 shadow-sm">
            <h1 className="text-lg font-extrabold text-ink">
              حدث خطأ غير متوقع / Unexpected error
            </h1>
            <p className="mt-2 text-sm text-muted">
              تم تسجيل الخطأ تلقائيًا للمراجعة. اضغط إعادة التحميل للمتابعة.
            </p>
            <button
              type="button"
              onClick={() => window.location.reload()}
              className="mt-5 min-h-11 rounded-xl bg-brand px-6 text-sm font-bold text-white hover:bg-brand-hover"
            >
              إعادة التحميل / Reload
            </button>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}
