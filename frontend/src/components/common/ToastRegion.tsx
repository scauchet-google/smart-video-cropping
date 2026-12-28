import { AlertCircle, AlertTriangle, CheckCircle2, Info, X } from "lucide-react";
import { create } from "zustand";
import { cn } from "@/lib/utils";

export type ToastTone = "info" | "success" | "warning" | "error";

export interface ToastItem {
  id: string;
  tone: ToastTone;
  message: string;
}

interface ToastState {
  toasts: ToastItem[];
  pushToast: (tone: ToastTone, message: string) => void;
  dismissToast: (id: string) => void;
}

const TOAST_TIMERS = new Map<string, ReturnType<typeof setTimeout>>();

export const useToastStore = create<ToastState>((set, get) => ({
  toasts: [],
  pushToast: (tone, message) => {
    const id =
      typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
        ? crypto.randomUUID()
        : `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;

    set((state) => ({
      toasts: [...state.toasts.slice(-3), { id, tone, message }],
    }));

    const durationMs = tone === "error" ? 7000 : 4500;
    const timer = setTimeout(() => {
      TOAST_TIMERS.delete(id);
      get().dismissToast(id);
    }, durationMs);
    TOAST_TIMERS.set(id, timer);
  },
  dismissToast: (id) => {
    const existing = TOAST_TIMERS.get(id);
    if (existing) {
      clearTimeout(existing);
      TOAST_TIMERS.delete(id);
    }
    set((state) => ({
      toasts: state.toasts.filter((item) => item.id !== id),
    }));
  },
}));

const TONE_STYLES: Record<ToastTone, { border: string; iconClass: string; Icon: typeof Info }> = {
  info: {
    border: "border-status-analyzing/35",
    iconClass: "text-status-analyzing",
    Icon: Info,
  },
  success: {
    border: "border-status-success/35",
    iconClass: "text-status-success",
    Icon: CheckCircle2,
  },
  warning: {
    border: "border-status-warning/35",
    iconClass: "text-status-warning",
    Icon: AlertTriangle,
  },
  error: {
    border: "border-status-error/35",
    iconClass: "text-status-error",
    Icon: AlertCircle,
  },
};

export function ToastRegion() {
  const toasts = useToastStore((s) => s.toasts);
  const dismissToast = useToastStore((s) => s.dismissToast);

  return (
    <section
      aria-label="Notifications"
      aria-live="polite"
      aria-atomic="false"
      className="pointer-events-none fixed bottom-4 left-4 z-50 flex w-full max-w-[calc(100vw-2rem)] flex-col gap-2 sm:max-w-sm"
    >
      {toasts.map((toast) => {
        const { border, iconClass, Icon } = TONE_STYLES[toast.tone];
        return (
          <output
            key={toast.id}
            className={cn(
              "pointer-events-auto flex items-start gap-2.5 rounded-[var(--radius-lg)] border bg-surface-elevated px-3.5 py-3 text-sm text-fg shadow-[0_8px_24px_rgba(0,0,0,0.55)]",
              border,
            )}
          >
            <Icon className={cn("mt-0.5 h-4 w-4 shrink-0", iconClass)} aria-hidden="true" />
            <p className="min-w-0 flex-1 text-sm leading-snug text-fg">{toast.message}</p>
            <button
              type="button"
              onClick={() => dismissToast(toast.id)}
              aria-label="Dismiss notification"
              className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-[var(--radius-sm)] text-fg-muted transition-colors duration-100 hover:bg-surface hover:text-fg focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
            >
              <X className="h-4 w-4" aria-hidden="true" />
            </button>
          </output>
        );
      })}
    </section>
  );
}
