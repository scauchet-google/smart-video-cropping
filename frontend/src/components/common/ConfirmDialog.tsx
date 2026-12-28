import { Loader2 } from "lucide-react";
import { useEffect, useId, useRef } from "react";
import { cn } from "@/lib/utils";

export interface ConfirmDialogProps {
  open: boolean;
  title: string;
  description: string;
  confirmLabel?: string;
  cancelLabel?: string;
  destructive?: boolean;
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}

export function ConfirmDialog({
  open,
  title,
  description,
  confirmLabel = "Confirm",
  cancelLabel = "Cancel",
  destructive = false,
  busy = false,
  onConfirm,
  onCancel,
}: ConfirmDialogProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const cancelBtnRef = useRef<HTMLButtonElement>(null);
  const confirmBtnRef = useRef<HTMLButtonElement>(null);
  const titleId = useId();
  const descId = useId();

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;

    if (open) {
      if (!dialog.open) {
        if (typeof dialog.showModal === "function") {
          dialog.showModal();
        } else {
          dialog.setAttribute("open", "");
        }
      }
      // Focus the safe action for destructive confirmations, or primary action otherwise.
      if (destructive) {
        cancelBtnRef.current?.focus();
      } else {
        confirmBtnRef.current?.focus();
      }
    } else if (dialog.open) {
      if (typeof dialog.close === "function") {
        dialog.close();
      } else {
        dialog.removeAttribute("open");
      }
      dialog.returnValue = "";
    }
  }, [open, destructive]);

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby={titleId}
      aria-describedby={descId}
      onCancel={(e) => {
        e.preventDefault();
        if (!busy) {
          onCancel();
        }
      }}
      onKeyDown={(e) => {
        if (e.key === "Escape" && !busy) {
          e.preventDefault();
          onCancel();
        }
      }}
      className="m-auto w-[calc(100%-2rem)] max-w-md rounded-[var(--radius-lg)] border border-border-strong bg-surface p-6 text-fg shadow-[0_12px_32px_rgba(0,0,0,0.65)]"
    >
      <div className="space-y-3">
        <h2 id={titleId} className="text-base font-semibold tracking-tight text-fg">
          {title}
        </h2>
        <p id={descId} className="text-sm leading-relaxed text-fg-secondary">
          {description}
        </p>
      </div>

      <div className="mt-6 flex flex-wrap items-center justify-end gap-2.5">
        <button
          ref={cancelBtnRef}
          type="button"
          disabled={busy}
          onClick={onCancel}
          className="inline-flex min-h-9 items-center justify-center rounded-[var(--radius-md)] border border-border-strong bg-surface-elevated px-3.5 py-2 text-sm font-medium text-fg transition-colors duration-150 hover:bg-surface disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
        >
          {cancelLabel}
        </button>
        <button
          ref={confirmBtnRef}
          type="button"
          disabled={busy}
          onClick={onConfirm}
          className={cn(
            "inline-flex min-h-9 items-center justify-center gap-2 rounded-[var(--radius-md)] px-3.5 py-2 text-sm font-medium transition-colors duration-150 disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2",
            destructive
              ? "bg-status-error text-bg hover:bg-status-error/90 focus-visible:outline-status-error"
              : "bg-accent text-accent-fg hover:bg-accent-hover focus-visible:outline-accent",
          )}
        >
          {busy && <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />}
          {confirmLabel}
        </button>
      </div>
    </dialog>
  );
}
