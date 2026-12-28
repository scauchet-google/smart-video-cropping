import { ChevronDown, ChevronRight } from "lucide-react";
import { type ReactNode, useState } from "react";
import type {
  BillingTier,
  ContentPreset,
  SmoothingPreset,
  TargetAspect,
  WideFallback,
} from "@/api/schemas";
import { CONTENT_PRESET_OPTIONS, getSmoothingLabel, SMOOTHING_PRESET_OPTIONS } from "@/lib/labels";
import { cn } from "@/lib/utils";

export interface PresetConfig {
  contentPreset: ContentPreset;
  smoothingPreset: SmoothingPreset;
  wideFallback: WideFallback;
  targetAspect: TargetAspect;
  billingTier: BillingTier;
}

export interface PresetSelectorProps {
  contentPreset: ContentPreset;
  smoothingPreset: SmoothingPreset;
  disabled?: boolean;
  actionSlot?: ReactNode;
  onContentPresetChange: (preset: ContentPreset) => void;
  onSmoothingPresetChange: (preset: SmoothingPreset) => void;
}

export function PresetSelector({
  contentPreset,
  smoothingPreset,
  disabled = false,
  actionSlot,
  onContentPresetChange,
  onSmoothingPresetChange,
}: PresetSelectorProps) {
  const [advancedOpen, setAdvancedOpen] = useState(false);

  return (
    <div className="space-y-3.5">
      {/* Single primary decision */}
      <fieldset
        disabled={disabled}
        className="space-y-2.5 rounded-[var(--radius-lg)] border border-border bg-surface p-4"
      >
        <legend className="px-0.5 text-sm font-medium text-fg">What kind of video is this?</legend>
        <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
          {CONTENT_PRESET_OPTIONS.map((opt) => {
            const selected = contentPreset === opt.value;
            return (
              <label
                key={opt.value}
                className={cn(
                  "flex cursor-pointer flex-col rounded-[var(--radius-md)] border p-3 transition-colors duration-150 has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-accent",
                  selected
                    ? "border-accent bg-accent/12"
                    : "border-border-strong bg-surface-elevated/40 hover:border-fg-muted hover:bg-surface-elevated",
                  disabled && "cursor-not-allowed opacity-60",
                )}
              >
                <input
                  type="radio"
                  name="content_preset"
                  value={opt.value}
                  checked={selected}
                  onChange={() => onContentPresetChange(opt.value)}
                  className="sr-only"
                />
                <span className="text-sm font-medium text-fg">{opt.label}</span>
                <span className="mt-1 text-xs leading-snug text-fg-muted">{opt.description}</span>
              </label>
            );
          })}
        </div>
      </fieldset>

      {/* Primary Start CTA right below the single decision */}
      {actionSlot}

      {/* Collapsed Advanced disclosure: Camera movement only */}
      <div className="rounded-[var(--radius-lg)] border border-border bg-surface">
        <button
          type="button"
          aria-expanded={advancedOpen}
          onClick={() => setAdvancedOpen((prev) => !prev)}
          className="flex min-h-10 w-full items-center justify-between gap-3 px-4 py-2 text-left transition-colors duration-100 hover:bg-surface-elevated/60 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
        >
          <span className="flex items-center gap-2 text-sm font-medium text-fg">
            {advancedOpen ? (
              <ChevronDown className="h-4 w-4 text-fg-muted" aria-hidden="true" />
            ) : (
              <ChevronRight className="h-4 w-4 text-fg-muted" aria-hidden="true" />
            )}
            Advanced
          </span>
          <span className="text-xs text-fg-muted">
            Camera movement:{" "}
            <span className="text-fg-secondary">{getSmoothingLabel(smoothingPreset)}</span>
          </span>
        </button>

        {advancedOpen && (
          <div className="border-t border-border p-4">
            <fieldset disabled={disabled} className="space-y-2.5">
              <legend className="text-xs font-semibold text-fg-secondary">Camera movement</legend>
              <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
                {SMOOTHING_PRESET_OPTIONS.map((opt) => {
                  const selected = smoothingPreset === opt.value;
                  return (
                    <label
                      key={opt.value}
                      className={cn(
                        "flex cursor-pointer flex-col rounded-[var(--radius-md)] border p-3 transition-colors duration-150 has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-accent",
                        selected
                          ? "border-accent bg-accent/12"
                          : "border-border-strong bg-surface-elevated/40 hover:border-fg-muted hover:bg-surface-elevated",
                        disabled && "cursor-not-allowed opacity-60",
                      )}
                    >
                      <input
                        type="radio"
                        name="smoothing_preset"
                        value={opt.value}
                        checked={selected}
                        onChange={() => onSmoothingPresetChange(opt.value)}
                        className="sr-only"
                      />
                      <span className="text-sm font-medium text-fg">{opt.label}</span>
                      <span className="mt-1 text-xs leading-snug text-fg-muted">
                        {opt.description}
                      </span>
                    </label>
                  );
                })}
              </div>
            </fieldset>
          </div>
        )}
      </div>
    </div>
  );
}
