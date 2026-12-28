import { ChevronDown, ChevronRight, Film, Loader2, Play, RotateCcw } from "lucide-react";
import { type RefObject, useCallback, useEffect, useState } from "react";
import { apiUrl, listDemos } from "@/api/client";
import type { DemoItem } from "@/api/schemas";
import { FrameGlyph } from "@/components/common/FrameGlyph";
import { cn } from "@/lib/utils";
import { formatTimecode } from "@/lib/videoSync";

export interface SampleClipsDrawerProps {
  defaultOpen?: boolean;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  disabled?: boolean;
  launchingDemoId?: string | null;
  highlighted?: boolean;
  headerButtonRef?: RefObject<HTMLButtonElement | null>;
  onLaunchDemo: (demo: DemoItem) => void;
}

export function SampleClipsDrawer({
  defaultOpen = true,
  open: controlledOpen,
  onOpenChange,
  disabled = false,
  launchingDemoId = null,
  highlighted = false,
  headerButtonRef,
  onLaunchDemo,
}: SampleClipsDrawerProps) {
  const [internalOpen, setInternalOpen] = useState(defaultOpen);
  const open = controlledOpen ?? internalOpen;
  const setOpen = (next: boolean) => {
    if (controlledOpen === undefined) {
      setInternalOpen(next);
    }
    onOpenChange?.(next);
  };

  const [demos, setDemos] = useState<DemoItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loadedOnce, setLoadedOnce] = useState(false);
  const [failedPosters, setFailedPosters] = useState<ReadonlySet<string>>(() => new Set());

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
      className={cn(
        "rounded-[var(--radius-lg)] border bg-surface",
        highlighted ? "border-accent/60" : "border-border",
      )}
    >
      <button
        ref={headerButtonRef}
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="flex min-h-11 w-full items-center justify-between gap-3 px-4 py-2.5 text-left transition-colors duration-100 hover:bg-surface-elevated/60 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
      >
        <div className="flex items-center gap-2">
          <Film className="h-4 w-4 text-fg-secondary" aria-hidden="true" />
          <span className="text-sm font-medium text-fg">
            {highlighted ? "Sample clips" : "Or try a sample clip"}
          </span>
          {loadedOnce && demos.length > 0 && (
            <span className="rounded-full border border-border-strong bg-surface-elevated px-2 py-0.5 font-mono text-xs tabular-nums text-fg-muted">
              {demos.length}
            </span>
          )}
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
            <div className="grid grid-cols-[repeat(auto-fill,minmax(210px,1fr))] gap-3.5">
              {["sk-1", "sk-2", "sk-3", "sk-4", "sk-5", "sk-6"].map((id) => (
                <div
                  key={id}
                  className="aspect-video animate-pulse rounded-[var(--radius-md)] border border-border bg-surface-elevated"
                />
              ))}
            </div>
          ) : error ? (
            <div className="flex items-center justify-between gap-3 rounded-[var(--radius-md)] border border-status-error/35 bg-status-error/10 px-3 py-2 text-xs text-status-error">
              <span>{error}</span>
              <button
                type="button"
                onClick={() => void fetchDemos()}
                className="inline-flex min-h-7 shrink-0 items-center gap-1 rounded-[var(--radius-sm)] border border-status-error/40 px-2.5 py-1 text-xs font-medium text-fg hover:bg-surface-elevated"
              >
                <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
                Retry
              </button>
            </div>
          ) : demos.length === 0 ? (
            <p className="text-xs text-fg-muted">No sample clips are available right now.</p>
          ) : (
            <div className="grid grid-cols-[repeat(auto-fill,minmax(210px,1fr))] gap-3.5">
              {demos.map((demo) => {
                const isLaunching = launchingDemoId === demo.demo_id;
                const hasPoster = Boolean(demo.thumbnail_url) && !failedPosters.has(demo.demo_id);
                return (
                  <div
                    key={demo.demo_id}
                    className="flex min-w-0 flex-col overflow-hidden rounded-[var(--radius-md)] border border-border-strong bg-bg transition-colors duration-100 hover:border-fg-muted/50"
                  >
                    <div className="relative flex aspect-video w-full items-center justify-center overflow-hidden border-b border-border bg-surface-elevated">
                      {hasPoster && demo.thumbnail_url ? (
                        <img
                          src={
                            demo.thumbnail_url.startsWith("/")
                              ? apiUrl(demo.thumbnail_url)
                              : demo.thumbnail_url
                          }
                          alt={`Poster for ${demo.title}`}
                          className="block h-full w-full object-cover"
                          onError={() =>
                            setFailedPosters((prev) => {
                              if (prev.has(demo.demo_id)) return prev;
                              const next = new Set(prev);
                              next.add(demo.demo_id);
                              return next;
                            })
                          }
                        />
                      ) : (
                        <FrameGlyph className="h-9 w-16 text-fg-muted" />
                      )}
                      {demo.duration_sec > 0 && (
                        <span className="absolute right-2 bottom-2 rounded-[var(--radius-sm)] border border-border-strong bg-bg/90 px-1.5 py-0.5 font-mono text-xs tabular-nums text-fg">
                          {formatTimecode(demo.duration_sec)}
                        </span>
                      )}
                    </div>

                    <div className="flex items-center justify-between gap-2 px-3 py-2.5">
                      <div className="min-w-0 flex-1">
                        <p className="truncate text-xs font-medium text-fg" title={demo.title}>
                          {demo.title}
                        </p>
                        <p className="mt-0.5 truncate text-xs text-fg-muted" title={demo.archetype}>
                          {demo.archetype}
                        </p>
                      </div>

                      <button
                        type="button"
                        disabled={disabled || launchingDemoId !== null}
                        onClick={() => onLaunchDemo(demo)}
                        aria-label={`Run ${demo.title}`}
                        className="inline-flex min-h-8 shrink-0 items-center gap-1 rounded-[var(--radius-md)] border border-border-strong bg-surface-elevated px-2.5 py-1 text-xs font-medium text-fg transition-colors duration-100 hover:border-accent hover:bg-accent hover:text-accent-fg disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
                      >
                        {isLaunching ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                        ) : (
                          <Play className="h-3.5 w-3.5" aria-hidden="true" />
                        )}
                        Run
                      </button>
                    </div>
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
