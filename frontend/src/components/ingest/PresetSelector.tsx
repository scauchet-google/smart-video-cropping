import type {
  BillingTier,
  ContentPreset,
  SmoothingPreset,
  TargetAspect,
  WideFallback,
} from "@/api/schemas";
import { cn } from "@/lib/utils";

export interface PresetConfig {
  contentPreset: ContentPreset;
  smoothingPreset: SmoothingPreset;
  wideFallback: WideFallback;
  targetAspect: TargetAspect;
  billingTier: BillingTier;
}

interface OptionMeta<T extends string> {
  value: T;
  label: string;
  description: string;
  disabled?: boolean;
  badge?: string;
}

const CONTENT_PRESETS: readonly OptionMeta<ContentPreset>[] = [
  {
    value: "AUTO_DIRECTOR",
    label: "Auto-Director",
    description: "Balances subject tracking, speaker cuts, split-screen, and fit-width per shot.",
  },
  {
    value: "SPEAKER_INTERVIEW",
    label: "Speaker / Interview",
    description: "Prioritizes active speaker diarization, eye headroom, and nose-room.",
  },
  {
    value: "SPORTS_ACTION",
    label: "Sports / Action",
    description: "Fast camera tracking with motion lead and open-vocabulary ball/athlete focus.",
  },
  {
    value: "SCREEN_DEMO",
    label: "Screen Demo / Slides",
    description: "Preserves readable UI, slides, and lower-thirds using fit-width blur padding.",
  },
];

const SMOOTHING_PRESETS: readonly OptionMeta<SmoothingPreset>[] = [
  {
    value: "LOCKED",
    label: "Locked",
    description: "Tripod-steady deadzone for talking heads & slides.",
  },
  {
    value: "CINEMATIC",
    label: "Cinematic",
    description: "Zero-phase smooth glide with subtle lead.",
  },
  {
    value: "RESPONSIVE",
    label: "Responsive",
    description: "Tight tracking for rapid sports & action.",
  },
];

const WIDE_FALLBACKS: readonly OptionMeta<WideFallback>[] = [
  {
    value: "FIT_WIDTH_BLUR_PAD",
    label: "Fit-Width + Blur Pad",
    description: "Shows full 16:9 width over a blurred matte on wide/untracked shots.",
  },
  {
    value: "STATIC_CENTER",
    label: "Static Center Crop",
    description: "Locks a centered 9:16 window with zero horizontal motion.",
  },
];

const TARGET_ASPECTS: readonly OptionMeta<TargetAspect>[] = [
  { value: "9:16", label: "9:16", description: "Vertical (1080×1920)" },
  { value: "4:5", label: "4:5", description: "Feed portrait", disabled: true, badge: "Soon" },
  { value: "1:1", label: "1:1", description: "Square", disabled: true, badge: "Soon" },
];

const BILLING_TIERS: readonly OptionMeta<BillingTier>[] = [
  {
    value: "INTERACTIVE",
    label: "Interactive (Standard)",
    description: "Fastest synchronous Gemini & STT turnaround for active editing.",
  },
  {
    value: "ARCHIVE",
    label: "Archive (Batch / Flex)",
    description: "Lower-cost batch execution for 1h+ broadcast archives.",
  },
];

export interface PresetSelectorProps {
  value: PresetConfig;
  disabled?: boolean;
  onChange: (next: PresetConfig) => void;
}

export function PresetSelector({ value, disabled = false, onChange }: PresetSelectorProps) {
  return (
    <div className="space-y-5">
      {/* Content Preset */}
      <fieldset disabled={disabled} className="space-y-2.5">
        <legend className="text-xs font-semibold uppercase tracking-wider text-fg-secondary">
          Content Preset
        </legend>
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
          {CONTENT_PRESETS.map((opt) => {
            const selected = value.contentPreset === opt.value;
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
                  onChange={() => onChange({ ...value, contentPreset: opt.value })}
                  className="sr-only"
                />
                <span className="text-sm font-medium text-fg">{opt.label}</span>
                <span className="mt-1 text-xs leading-relaxed text-fg-muted">
                  {opt.description}
                </span>
              </label>
            );
          })}
        </div>
      </fieldset>

      {/* Camera Smoothing */}
      <fieldset disabled={disabled} className="space-y-2.5">
        <legend className="text-xs font-semibold uppercase tracking-wider text-fg-secondary">
          Camera Smoothing
        </legend>
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
          {SMOOTHING_PRESETS.map((opt) => {
            const selected = value.smoothingPreset === opt.value;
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
                  onChange={() => onChange({ ...value, smoothingPreset: opt.value })}
                  className="sr-only"
                />
                <span className="text-sm font-medium text-fg">{opt.label}</span>
                <span className="mt-1 text-xs leading-snug text-fg-muted">{opt.description}</span>
              </label>
            );
          })}
        </div>
      </fieldset>

      {/* Wide / Untracked Shot Fallback */}
      <fieldset disabled={disabled} className="space-y-2.5">
        <legend className="text-xs font-semibold uppercase tracking-wider text-fg-secondary">
          Wide / Untracked Fallback
        </legend>
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
          {WIDE_FALLBACKS.map((opt) => {
            const selected = value.wideFallback === opt.value;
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
                  name="wide_fallback"
                  value={opt.value}
                  checked={selected}
                  onChange={() => onChange({ ...value, wideFallback: opt.value })}
                  className="sr-only"
                />
                <span className="text-sm font-medium text-fg">{opt.label}</span>
                <span className="mt-1 text-xs leading-snug text-fg-muted">{opt.description}</span>
              </label>
            );
          })}
        </div>
      </fieldset>

      {/* Target Aspect & Billing Tier */}
      <div className="grid grid-cols-1 gap-5 sm:grid-cols-2">
        <fieldset disabled={disabled} className="space-y-2.5">
          <legend className="text-xs font-semibold uppercase tracking-wider text-fg-secondary">
            Target Aspect
          </legend>
          <div className="grid grid-cols-3 gap-2">
            {TARGET_ASPECTS.map((opt) => {
              const selected = value.targetAspect === opt.value;
              const isDisabled = disabled || Boolean(opt.disabled);
              return (
                <label
                  key={opt.value}
                  className={cn(
                    "flex flex-col items-center justify-center rounded-[var(--radius-md)] border px-2 py-2.5 text-center transition-colors duration-150 has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-accent",
                    isDisabled
                      ? "cursor-not-allowed border-border bg-bg opacity-55"
                      : selected
                        ? "cursor-pointer border-accent bg-accent/12"
                        : "cursor-pointer border-border-strong bg-surface-elevated/40 hover:border-fg-muted",
                  )}
                >
                  <input
                    type="radio"
                    name="target_aspect"
                    value={opt.value}
                    disabled={isDisabled}
                    checked={selected}
                    onChange={() => onChange({ ...value, targetAspect: opt.value })}
                    className="sr-only"
                  />
                  <span className="font-mono text-sm font-semibold tabular-nums text-fg">
                    {opt.label}
                  </span>
                  {opt.badge ? (
                    <span className="mt-0.5 font-mono text-[10px] uppercase text-fg-muted">
                      {opt.badge}
                    </span>
                  ) : (
                    <span className="mt-0.5 text-[11px] text-fg-muted">1080p</span>
                  )}
                </label>
              );
            })}
          </div>
        </fieldset>

        <fieldset disabled={disabled} className="space-y-2.5">
          <legend className="text-xs font-semibold uppercase tracking-wider text-fg-secondary">
            Processing Priority
          </legend>
          <div className="grid grid-cols-1 gap-2">
            {BILLING_TIERS.map((opt) => {
              const selected = value.billingTier === opt.value;
              return (
                <label
                  key={opt.value}
                  className={cn(
                    "flex cursor-pointer items-start justify-between gap-2 rounded-[var(--radius-md)] border px-3 py-2 transition-colors duration-150 has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-accent",
                    selected
                      ? "border-accent bg-accent/12"
                      : "border-border-strong bg-surface-elevated/40 hover:border-fg-muted",
                    disabled && "cursor-not-allowed opacity-60",
                  )}
                >
                  <input
                    type="radio"
                    name="billing_tier"
                    value={opt.value}
                    checked={selected}
                    onChange={() => onChange({ ...value, billingTier: opt.value })}
                    className="sr-only"
                  />
                  <div>
                    <span className="block text-xs font-medium text-fg">{opt.label}</span>
                    <span className="block text-[11px] text-fg-muted">{opt.description}</span>
                  </div>
                </label>
              );
            })}
          </div>
        </fieldset>
      </div>
    </div>
  );
}
