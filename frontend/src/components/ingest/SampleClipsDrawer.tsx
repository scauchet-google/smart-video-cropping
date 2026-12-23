import { ChevronDown, ChevronRight, Clock, Film, Loader2, Play, RotateCcw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { listDemos } from "@/api/client";
import type { DemoItem } from "@/api/schemas";
import { formatTimecode } from "@/lib/videoSync";

export interface SampleClipsDrawerProps {
  defaultOpen?: boolean;
  disabled?: boolean;
  launchingDemoId?: string | null;
  onLaunchDemo: (demo: DemoItem) => void;
}

export function SampleClipsDrawer({
  defaultOpen = false,
  disabled = false,
  launchingDemoId = null,
  onLaunchDemo,
}: SampleClipsDrawerProps) {
  const [open, setOpen] = useState(defaultOpen);
  const [demos, setDemos] = useState<DemoItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loadedOnce, setLoadedOnce] = useState(false);

  const fetchDemos = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError(null);
    try {
      const res = await listDemos(signal);
      setDemos(res.demos);
      setLoadedOnce(true);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      setError(err instanceof Error ? err.message : "Failed to load sample clips.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!open || loadedOnce) return;
    const controller = new AbortController();
    void fetchDemos(controller.signal);
    return () => controller.abort();
  }, [open, loadedOnce, fetchDemos]);

  return (
    <section
      aria-label="Sample clips"
      className="rounded-[var(--radius-lg)] border border-border bg-surface"
    >
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((prev) => !prev)}
        className="flex w-full items-center justify-between gap-3 px-4 py-3 text-left transition-colors duration-100 hover:bg-surface-elevated/60 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
      >
        <div className="flex items-center gap-2.5">
          <Film className="h-4 w-4 text-status-analyzing" aria-hidden="true" />
          <div>
            <span className="block text-sm font-medium text-fg">Try a Sample Clip</span>
            <span className="block text-xs text-fg-muted">
              Launch an allowlisted 16:9 clip without uploading a local file
            </span>
          </div>
        </div>
        {open ? (
          <ChevronDown className="h-4 w-4 shrink-0 text-fg-muted" aria-hidden="true" />
        ) : (
          <ChevronRight className="h-4 w-4 shrink-0 text-fg-muted" aria-hidden="true" />
        )}
      </button>

      {open && (
        <div className="border-t border-border p-4">
          {loading ? (
            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
              {["sk-1", "sk-2", "sk-3", "sk-4"].map((id) => (
                <div
                  key={id}
                  className="h-20 animate-pulse rounded-[var(--radius-md)] border border-border bg-surface-elevated"
                />
              ))}
            </div>
          ) : error ? (
            <div className="flex items-center justify-between gap-3 rounded-[var(--radius-md)] border border-status-error/35 bg-status-error/10 px-3 py-2.5 text-xs text-status-error">
              <span>{error}</span>
              <button
                type="button"
                onClick={() => void fetchDemos()}
                className="inline-flex shrink-0 items-center gap-1 rounded-[var(--radius-sm)] border border-status-error/40 px-2 py-1 font-medium text-fg hover:bg-surface-elevated"
              >
                <RotateCcw className="h-3 w-3" aria-hidden="true" />
                Retry
              </button>
            </div>
          ) : demos.length === 0 ? (
            <p className="text-xs text-fg-muted">
              No server sample clips are configured for this environment.
            </p>
          ) : (
            <div className="grid max-h-96 grid-cols-1 gap-2.5 overflow-y-auto pr-1 sm:grid-cols-2">
              {demos.map((demo) => {
                const isLaunching = launchingDemoId === demo.demo_id;
                return (
                  <div
                    key={demo.demo_id}
                    className="flex items-center justify-between gap-3 rounded-[var(--radius-md)] border border-border-strong bg-bg px-3 py-2.5"
                  >
                    <div className="min-w-0 flex-1 space-y-1">
                      <div className="flex items-center gap-2">
                        <span className="truncate text-sm font-medium text-fg">{demo.title}</span>
                      </div>
                      <div className="flex flex-wrap items-center gap-2 text-xs text-fg-muted">
                        <span className="rounded-[var(--radius-sm)] border border-border-strong bg-surface-elevated px-1.5 py-0.5 font-mono text-[10px] text-fg-secondary">
                          {demo.archetype}
                        </span>
                        {demo.duration_sec > 0 && (
                          <span className="font-mono tabular-nums">
                            {formatTimecode(demo.duration_sec)}
                          </span>
                        )}
                        {demo.est_seconds > 0 && (
                          <span className="inline-flex items-center gap-1 font-mono tabular-nums">
                            <Clock className="h-3 w-3" aria-hidden="true" />~{demo.est_seconds}s
                          </span>
                        )}
                      </div>
                    </div>

                    <button
                      type="button"
                      disabled={disabled || launchingDemoId !== null}
                      onClick={() => onLaunchDemo(demo)}
                      className="inline-flex shrink-0 items-center gap-1.5 rounded-[var(--radius-md)] border border-border-strong bg-surface-elevated px-2.5 py-1.5 text-xs font-medium text-fg transition-colors duration-100 hover:border-accent hover:bg-accent hover:text-accent-fg disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
                    >
                      {isLaunching ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                      ) : (
                        <Play className="h-3.5 w-3.5" aria-hidden="true" />
                      )}
                      Run
                    </button>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
