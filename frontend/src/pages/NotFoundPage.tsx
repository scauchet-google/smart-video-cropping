import { ArrowLeft, Plus } from "lucide-react";
import { Link } from "react-router-dom";

export function NotFoundPage() {
  return (
    <div className="mx-auto flex w-full max-w-lg flex-1 flex-col items-center justify-center py-20 text-center">
      <span className="rounded-[var(--radius-sm)] border border-border-strong bg-surface-elevated px-2.5 py-1 font-mono text-xs font-medium tabular-nums text-fg-secondary">
        404
      </span>
      <h1 className="mt-4 text-2xl font-semibold tracking-[-0.02em] text-fg">Page not found</h1>
      <p className="mt-2 text-sm text-fg-muted">
        This studio route does not exist or the job link is invalid.
      </p>
      <div className="mt-6 flex flex-wrap items-center justify-center gap-2.5">
        <Link
          to="/"
          className="inline-flex items-center gap-1.5 rounded-[var(--radius-md)] bg-accent px-4 py-2 text-sm font-medium text-accent-fg transition-colors duration-150 hover:bg-accent-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
        >
          <ArrowLeft className="h-4 w-4" aria-hidden="true" />
          Projects Dashboard
        </Link>
        <Link
          to="/new"
          className="inline-flex items-center gap-1.5 rounded-[var(--radius-md)] border border-border-strong bg-surface-elevated px-4 py-2 text-sm font-medium text-fg transition-colors duration-150 hover:bg-surface focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
        >
          <Plus className="h-4 w-4" aria-hidden="true" />
          New Reframe
        </Link>
      </div>
    </div>
  );
}
