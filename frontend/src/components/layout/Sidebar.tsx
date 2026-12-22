import { FolderKanban, Menu, Plus, X } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { checkHealth, type HealthCheckResult } from "@/api/client";
import { cn } from "@/lib/utils";

interface SidebarProps {
  compact?: boolean;
}

const NAV_ITEMS = [
  { name: "Projects", path: "/", icon: FolderKanban },
  { name: "New Reframe", path: "/new", icon: Plus },
] as const;

const HEALTH_META: Record<
  HealthCheckResult["status"],
  { label: string; dot: string; text: string }
> = {
  ready: {
    label: "API Ready",
    dot: "bg-status-success",
    text: "text-status-success",
  },
  degraded: {
    label: "API Degraded",
    dot: "bg-status-warning",
    text: "text-status-warning",
  },
  offline: {
    label: "API Offline",
    dot: "bg-status-error",
    text: "text-status-error",
  },
};

export function Sidebar({ compact = false }: SidebarProps) {
  const location = useLocation();
  const [mobileOpen, setMobileOpen] = useState(false);
  const [health, setHealth] = useState<HealthCheckResult>({ status: "ready" });
  const [healthLoaded, setHealthLoaded] = useState(false);

  useEffect(() => {
    let active = true;
    const poll = async () => {
      const controller = new AbortController();
      try {
        const result = await checkHealth(controller.signal);
        if (active) {
          setHealth(result);
          setHealthLoaded(true);
        }
      } catch {
        // Ignore aborted probe
      }
    };

    void poll();
    const timer = setInterval(() => {
      void poll();
    }, 30000);

    return () => {
      active = false;
      clearInterval(timer);
    };
  }, []);

  const healthInfo = HEALTH_META[health.status];

  const isNavActive = (path: string) =>
    path === "/" ? location.pathname === "/" : location.pathname.startsWith(path);

  const renderLinks = (iconOnly: boolean) => (
    <nav aria-label="Primary navigation" className="flex flex-1 flex-col gap-1 px-2 py-3">
      {NAV_ITEMS.map((item) => {
        const active = isNavActive(item.path);
        const Icon = item.icon;
        return (
          <Link
            key={item.path}
            to={item.path}
            title={iconOnly ? item.name : undefined}
            aria-label={iconOnly ? item.name : undefined}
            aria-current={active ? "page" : undefined}
            onClick={() => setMobileOpen(false)}
            className={cn(
              "relative flex items-center gap-2.5 rounded-[var(--radius-md)] px-2.5 py-2 text-sm font-medium transition-colors duration-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent",
              iconOnly && "justify-center px-0",
              active
                ? "bg-surface-elevated text-fg"
                : "text-fg-muted hover:bg-surface-elevated/70 hover:text-fg",
            )}
          >
            {active && (
              <span
                aria-hidden="true"
                className="absolute left-0 top-1.5 bottom-1.5 w-0.5 rounded-r bg-accent"
              />
            )}
            <Icon
              className={cn("h-4 w-4 shrink-0", active ? "text-fg" : "text-fg-muted")}
              aria-hidden="true"
            />
            {!iconOnly && <span className="truncate">{item.name}</span>}
          </Link>
        );
      })}
    </nav>
  );

  const renderHealthStatus = (iconOnly: boolean) => (
    <div
      title={healthLoaded ? healthInfo.label : "Checking API status"}
      className={cn(
        "flex items-center gap-2 rounded-[var(--radius-md)] border border-border bg-bg px-2.5 py-2 text-xs",
        iconOnly && "justify-center px-0",
      )}
    >
      <span
        className={cn(
          "h-2 w-2 shrink-0 rounded-full",
          healthLoaded ? healthInfo.dot : "bg-fg-muted animate-pulse",
        )}
        aria-hidden="true"
      />
      {!iconOnly && (
        <span
          className={cn("font-mono text-[11px]", healthLoaded ? healthInfo.text : "text-fg-muted")}
        >
          {healthLoaded ? healthInfo.label : "Checking…"}
        </span>
      )}
    </div>
  );

  return (
    <>
      {/* Mobile top bar (< 768px) */}
      <header className="flex h-12 shrink-0 items-center justify-between border-b border-border bg-surface px-4 md:hidden">
        <Link
          to="/"
          className="flex items-center gap-2 text-sm font-semibold tracking-tight text-fg"
        >
          <span className="flex h-6 w-6 items-center justify-center rounded-[var(--radius-sm)] bg-accent font-mono text-[10px] font-semibold text-accent-fg">
            9:16
          </span>
          <span>Reframe Studio</span>
        </Link>

        <div className="flex items-center gap-2">
          <span
            className={cn(
              "inline-flex items-center gap-1.5 font-mono text-[11px]",
              healthLoaded ? healthInfo.text : "text-fg-muted",
            )}
          >
            <span
              className={cn(
                "h-1.5 w-1.5 rounded-full",
                healthLoaded ? healthInfo.dot : "bg-fg-muted",
              )}
              aria-hidden="true"
            />
            {healthLoaded ? healthInfo.label : "…"}
          </span>
          <button
            type="button"
            aria-label={mobileOpen ? "Close navigation menu" : "Open navigation menu"}
            aria-expanded={mobileOpen}
            onClick={() => setMobileOpen((prev) => !prev)}
            className="rounded-[var(--radius-md)] border border-border-strong bg-surface-elevated p-1.5 text-fg focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
          >
            {mobileOpen ? (
              <X className="h-4 w-4" aria-hidden="true" />
            ) : (
              <Menu className="h-4 w-4" aria-hidden="true" />
            )}
          </button>
        </div>
      </header>

      {/* Mobile slide-down nav drawer */}
      {mobileOpen && (
        <div className="border-b border-border bg-surface px-2 pb-3 md:hidden">
          {renderLinks(false)}
          <div className="px-2">{renderHealthStatus(false)}</div>
        </div>
      )}

      {/* Desktop persistent sidebar rail */}
      <aside
        className={cn(
          "hidden shrink-0 flex-col border-r border-border bg-surface md:flex",
          compact ? "w-14" : "w-56",
        )}
      >
        <div
          className={cn(
            "flex h-12 shrink-0 items-center border-b border-border",
            compact ? "justify-center px-2" : "px-4",
          )}
        >
          <Link
            to="/"
            title="Reframe Studio"
            className="flex items-center gap-2.5 text-sm font-semibold tracking-tight text-fg focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
          >
            <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-[var(--radius-sm)] bg-accent font-mono text-[10px] font-semibold text-accent-fg">
              9:16
            </span>
            {!compact && (
              <span className="flex items-center gap-1.5 truncate">
                <span>Reframe Studio</span>
                <span className="rounded-[var(--radius-sm)] border border-border-strong bg-surface-elevated px-1 py-0.5 font-mono text-[10px] text-fg-muted">
                  V3
                </span>
              </span>
            )}
          </Link>
        </div>

        {renderLinks(compact)}

        <div className={cn("border-t border-border p-2.5", compact && "px-2")}>
          {renderHealthStatus(compact)}
        </div>
      </aside>
    </>
  );
}
