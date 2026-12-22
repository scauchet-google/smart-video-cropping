import {
  AlertTriangle,
  Check,
  Film,
  Plus,
  Redo2,
  RotateCcw,
  Save,
  Trash2,
  Undo2,
} from "lucide-react";
import type {
  FramingMode,
  FramingPlan,
  ManualCropKeyframe,
  ShotDecision,
  SmoothingPreset,
  Track,
} from "@/api/schemas";
import { cn } from "@/lib/utils";
import { formatTimecode } from "@/lib/videoSync";

const FRAMING_MODES: ReadonlyArray<{ value: FramingMode; label: string }> = [
  { value: "TRACK_SUBJECT", label: "Track Subject" },
  { value: "SPEAKER_CUT", label: "Speaker Cut" },
  { value: "SPLIT_SCREEN_2UP", label: "Split 2-Up" },
  { value: "FIT_WIDTH_BLUR_PAD", label: "Blur Pad" },
  { value: "STATIC_CENTER", label: "Static Center" },
  { value: "MANUAL_CROP", label: "Manual Crop" },
];

const SMOOTHING_PRESETS: readonly SmoothingPreset[] = ["LOCKED", "CINEMATIC", "RESPONSIVE"];

export interface ShotInspectorProps {
  segment: ShotDecision | null;
  plan: FramingPlan | null;
  tracks: readonly Track[];
  currentTime: number;
  fps: number;
  dirty: boolean;
  canUndo: boolean;
  canRedo: boolean;
  isSaving: boolean;
  isRendering: boolean;
  isCompletedJob: boolean;
  conflictBanner: string | null;
  onUpdateSegment: (segmentId: string, patch: Partial<ShotDecision>) => void;
  onAddKeyframe: (segmentId: string, keyframe: ManualCropKeyframe) => void;
  onResetSegment: (segmentId: string) => void;
  onUndo: () => void;
  onRedo: () => void;
  onSave: () => Promise<void>;
  onRender: () => Promise<void>;
  onReloadLatest: () => Promise<void>;
}

export function ShotInspector({
  segment,
  plan,
  tracks,
  currentTime,
  fps,
  dirty,
  canUndo,
  canRedo,
  isSaving,
  isRendering,
  isCompletedJob,
  conflictBanner,
  onUpdateSegment,
  onAddKeyframe,
  onResetSegment,
  onUndo,
  onRedo,
  onSave,
  onRender,
  onReloadLatest,
}: ShotInspectorProps) {
  const shotTracks = segment ? tracks.filter((t) => t.shot_id === segment.shot_id) : [];

  const handleModeChange = (mode: FramingMode) => {
    if (!segment) return;
    if (mode === "SPLIT_SCREEN_2UP") {
      const firstId = segment.primary_track_id ?? shotTracks[0]?.track_id ?? null;
      const secondId =
        segment.secondary_track_id && segment.secondary_track_id !== firstId
          ? segment.secondary_track_id
          : (shotTracks.find((t) => t.track_id !== firstId)?.track_id ?? null);
      onUpdateSegment(segment.segment_id, {
        framing_mode: mode,
        primary_track_id: firstId,
        secondary_track_id: secondId,
      });
      return;
    }
    if (mode === "STATIC_CENTER" || mode === "FIT_WIDTH_BLUR_PAD") {
      onUpdateSegment(segment.segment_id, {
        framing_mode: mode,
        primary_track_id: null,
        secondary_track_id: null,
      });
      return;
    }
    onUpdateSegment(segment.segment_id, { framing_mode: mode });
  };

  const splitInvalid =
    segment?.framing_mode === "SPLIT_SCREEN_2UP" &&
    (segment.primary_track_id === null ||
      segment.secondary_track_id === null ||
      segment.primary_track_id === segment.secondary_track_id);

  const activeManualZoom = segment?.manual_keyframes[0]?.zoom ?? 1.0;

  return (
    <aside className="w-[280px] shrink-0 border-l border-border bg-surface flex flex-col min-h-0">
      {/* Header: History + Reset */}
      <div className="flex items-center justify-between border-b border-border px-3 py-2">
        <span className="text-xs font-medium text-fg">Shot Inspector</span>
        <div className="flex items-center gap-1">
          <button
            type="button"
            disabled={!canUndo}
            onClick={onUndo}
            aria-label="Undo"
            title="Undo (Cmd/Ctrl+Z)"
            className="rounded p-1 text-fg-secondary hover:bg-surface-elevated hover:text-fg disabled:opacity-35"
          >
            <Undo2 className="h-3.5 w-3.5" aria-hidden="true" />
          </button>
          <button
            type="button"
            disabled={!canRedo}
            onClick={onRedo}
            aria-label="Redo"
            title="Redo (Cmd/Ctrl+Shift+Z)"
            className="rounded p-1 text-fg-secondary hover:bg-surface-elevated hover:text-fg disabled:opacity-35"
          >
            <Redo2 className="h-3.5 w-3.5" aria-hidden="true" />
          </button>
          {segment && (
            <button
              type="button"
              onClick={() => onResetSegment(segment.segment_id)}
              aria-label="Reset shot to AI default"
              title="Reset shot to AI default"
              className="rounded p-1 text-fg-secondary hover:bg-surface-elevated hover:text-fg"
            >
              <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
            </button>
          )}
        </div>
      </div>

      {/* HTTP 409 Optimistic Concurrency Conflict Banner */}
      {conflictBanner && (
        <div
          role="alert"
          className="border-b border-status-error/40 bg-status-error/10 p-3 space-y-2"
        >
          <div className="flex items-start gap-2">
            <AlertTriangle
              className="h-4 w-4 text-status-error shrink-0 mt-0.5"
              aria-hidden="true"
            />
            <p className="text-[11px] leading-snug text-fg-secondary">{conflictBanner}</p>
          </div>
          <button
            type="button"
            onClick={() => void onReloadLatest()}
            className="w-full rounded-md border border-border-strong bg-surface-elevated px-2.5 py-1 text-xs font-medium text-fg hover:bg-white/10"
          >
            Reload Latest EDL
          </button>
        </div>
      )}

      {/* Scrollable Inspector Controls */}
      <div className="flex-1 overflow-y-auto custom-scrollbar p-3 space-y-4">
        {!segment ? (
          <p className="text-xs text-fg-muted">Select a shot on the timeline to edit framing.</p>
        ) : (
          <>
            {/* Segment Summary + Reviewed Toggle */}
            <div className="flex items-center justify-between gap-2">
              <div className="min-w-0">
                <p className="font-mono text-xs font-medium text-fg truncate">{segment.shot_id}</p>
                <p className="font-mono text-[11px] tabular-nums text-fg-muted">
                  {formatTimecode(segment.start_time)}–{formatTimecode(segment.end_time)}
                </p>
              </div>
              <button
                type="button"
                onClick={() => onUpdateSegment(segment.segment_id, { reviewed: !segment.reviewed })}
                aria-pressed={segment.reviewed}
                className={cn(
                  "inline-flex items-center gap-1 rounded-md border px-2 py-1 text-[11px] font-medium transition-colors",
                  segment.reviewed
                    ? "border-status-success/50 bg-status-success/15 text-status-success"
                    : "border-border-strong bg-surface-elevated text-fg-secondary hover:text-fg",
                )}
              >
                <Check className="h-3 w-3" aria-hidden="true" />
                {segment.reviewed ? "Approved" : "Approve"}
              </button>
            </div>

            {/* Review Reasons & Rationale */}
            {(segment.review_reasons.length > 0 || segment.rationale) && (
              <div className="rounded-md border border-border bg-bg p-2.5 space-y-1.5">
                {segment.review_reasons.length > 0 && (
                  <div className="flex flex-wrap gap-1">
                    {segment.review_reasons.map((reason) => (
                      <span
                        key={reason}
                        className="rounded-sm border border-status-warning/40 bg-status-warning/15 px-1.5 py-0.5 font-mono text-[10px] text-status-warning"
                      >
                        {reason}
                      </span>
                    ))}
                  </div>
                )}
                {segment.rationale && (
                  <p className="text-[11px] leading-relaxed text-fg-muted">{segment.rationale}</p>
                )}
              </div>
            )}

            {/* 6 Framing Modes */}
            <div className="space-y-1.5">
              <p className="text-[11px] font-medium uppercase tracking-wider text-fg-muted">
                Framing Mode
              </p>
              <div className="grid grid-cols-2 gap-1.5">
                {FRAMING_MODES.map((m) => (
                  <button
                    key={m.value}
                    type="button"
                    onClick={() => handleModeChange(m.value)}
                    aria-pressed={segment.framing_mode === m.value}
                    className={cn(
                      "rounded-md border px-2 py-1.5 text-left text-[11px] font-medium transition-colors",
                      segment.framing_mode === m.value
                        ? "border-accent bg-accent/20 text-fg"
                        : "border-border-strong bg-surface-elevated text-fg-secondary hover:text-fg",
                    )}
                  >
                    {m.label}
                  </button>
                ))}
              </div>
            </div>

            {/* Mode-Specific Controls */}
            {segment.framing_mode === "TRACK_SUBJECT" && (
              <div className="space-y-1.5">
                <p className="text-[11px] font-medium uppercase tracking-wider text-fg-muted">
                  Target Track ({shotTracks.length})
                </p>
                {shotTracks.length === 0 ? (
                  <p className="text-xs text-fg-muted">
                    No tracked subjects in this shot. Switch to Blur Pad, Static Center, or Manual
                    Crop.
                  </p>
                ) : (
                  <div className="space-y-1">
                    {shotTracks.map((tr) => {
                      const active = segment.primary_track_id === tr.track_id;
                      return (
                        <button
                          key={tr.track_id}
                          type="button"
                          onClick={() =>
                            onUpdateSegment(segment.segment_id, {
                              primary_track_id: tr.track_id,
                            })
                          }
                          className={cn(
                            "flex w-full items-center justify-between rounded-md border px-2.5 py-1.5 text-xs transition-colors",
                            active
                              ? "border-track-primary bg-track-primary/15 text-fg"
                              : "border-border bg-bg text-fg-secondary hover:border-border-strong",
                          )}
                        >
                          <span className="truncate">
                            <span className="font-mono text-track-primary mr-1.5">
                              #{tr.track_id}
                            </span>
                            {tr.label}
                          </span>
                          <span className="font-mono text-[10px] tabular-nums text-fg-muted shrink-0 ml-2">
                            {Math.round((tr.mean_speaking_score ?? 0) * 100)}% spk
                          </span>
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
            )}

            {(segment.framing_mode === "SPEAKER_CUT" ||
              segment.framing_mode === "SPLIT_SCREEN_2UP") && (
              <div className="space-y-2.5">
                <label className="block space-y-1">
                  <span className="text-[11px] font-medium text-track-primary">
                    {segment.framing_mode === "SPLIT_SCREEN_2UP"
                      ? "Top Track (Primary)"
                      : "Primary Speaker"}
                  </span>
                  <select
                    value={segment.primary_track_id ?? ""}
                    onChange={(e) =>
                      onUpdateSegment(segment.segment_id, {
                        primary_track_id: e.target.value ? Number(e.target.value) : null,
                      })
                    }
                    className="w-full rounded-md border border-border-strong bg-surface-elevated px-2 py-1.5 text-xs text-fg"
                  >
                    <option value="">Select track...</option>
                    {shotTracks.map((tr) => (
                      <option key={tr.track_id} value={tr.track_id}>
                        #{tr.track_id} {tr.label} ({Math.round(tr.mean_speaking_score * 100)}% spk)
                      </option>
                    ))}
                  </select>
                </label>

                <label className="block space-y-1">
                  <span className="text-[11px] font-medium text-track-secondary">
                    {segment.framing_mode === "SPLIT_SCREEN_2UP"
                      ? "Bottom Track (Secondary)"
                      : "Secondary Speaker"}
                  </span>
                  <select
                    value={segment.secondary_track_id ?? ""}
                    onChange={(e) =>
                      onUpdateSegment(segment.segment_id, {
                        secondary_track_id: e.target.value ? Number(e.target.value) : null,
                      })
                    }
                    aria-invalid={splitInvalid}
                    className="w-full rounded-md border border-border-strong bg-surface-elevated px-2 py-1.5 text-xs text-fg"
                  >
                    <option value="">Select track...</option>
                    {shotTracks.map((tr) => (
                      <option key={tr.track_id} value={tr.track_id}>
                        #{tr.track_id} {tr.label} ({Math.round(tr.mean_speaking_score * 100)}% spk)
                      </option>
                    ))}
                  </select>
                </label>

                {splitInvalid && (
                  <p role="alert" className="text-[11px] text-status-error">
                    Split 2-Up requires two distinct tracks.
                  </p>
                )}
              </div>
            )}

            {segment.framing_mode === "FIT_WIDTH_BLUR_PAD" && (
              <div className="space-y-1.5">
                <div className="flex items-center justify-between text-xs">
                  <label htmlFor="blur-intensity-slider" className="text-fg-secondary">
                    Background Blur
                  </label>
                  <span className="font-mono text-[11px] tabular-nums text-fg">
                    {Math.round(segment.blur_intensity * 100)}%
                  </span>
                </div>
                <input
                  id="blur-intensity-slider"
                  type="range"
                  min={0}
                  max={1}
                  step={0.05}
                  value={segment.blur_intensity}
                  onChange={(e) =>
                    onUpdateSegment(segment.segment_id, {
                      blur_intensity: Number.parseFloat(e.target.value),
                    })
                  }
                  className="w-full"
                />
                <p className="text-[11px] text-fg-muted">
                  Set 0% for a flat dark matte behind full-width slides or lower-thirds.
                </p>
              </div>
            )}

            {segment.framing_mode === "STATIC_CENTER" && (
              <p className="rounded-md border border-border bg-bg p-2.5 text-[11px] text-fg-muted">
                Crop window locks horizontally centered with zero camera motion.
              </p>
            )}

            {segment.framing_mode === "MANUAL_CROP" && (
              <div className="space-y-3">
                <div className="space-y-1.5">
                  <div className="flex items-center justify-between text-xs">
                    <label htmlFor="manual-zoom-slider" className="text-fg-secondary">
                      Crop Zoom
                    </label>
                    <span className="font-mono text-[11px] tabular-nums text-fg">
                      {activeManualZoom.toFixed(2)}x
                    </span>
                  </div>
                  <input
                    id="manual-zoom-slider"
                    type="range"
                    min={1}
                    max={2.5}
                    step={0.05}
                    value={activeManualZoom}
                    onChange={(e) => {
                      const nextZoom = Number.parseFloat(e.target.value);
                      const updated = segment.manual_keyframes.map((kf) => ({
                        ...kf,
                        zoom: nextZoom,
                      }));
                      onUpdateSegment(segment.segment_id, { manual_keyframes: updated });
                    }}
                    className="w-full"
                  />
                  <p className="text-[11px] text-fg-muted">
                    Drag the crop frame on the 16:9 canvas to reposition.
                  </p>
                </div>

                <div className="space-y-1.5">
                  <div className="flex items-center justify-between">
                    <span className="text-[11px] font-medium uppercase tracking-wider text-fg-muted">
                      Keyframes ({segment.manual_keyframes.length})
                    </span>
                    <button
                      type="button"
                      onClick={() => {
                        const clampedT = Math.min(
                          segment.end_time,
                          Math.max(segment.start_time, currentTime),
                        );
                        const base = segment.manual_keyframes[0] ?? {
                          cx: 0.5,
                          cy: 0.5,
                          zoom: 1.0,
                        };
                        onAddKeyframe(segment.segment_id, {
                          frame_idx: Math.round(clampedT * fps),
                          time_sec: Number(clampedT.toFixed(3)),
                          cx: base.cx,
                          cy: base.cy,
                          zoom: base.zoom,
                        });
                      }}
                      className="inline-flex items-center gap-1 rounded border border-border-strong bg-surface-elevated px-2 py-0.5 text-[11px] text-fg hover:bg-white/10"
                    >
                      <Plus className="h-3 w-3" aria-hidden="true" />
                      Add at Playhead
                    </button>
                  </div>

                  <div className="space-y-1">
                    {segment.manual_keyframes.map((kf) => (
                      <div
                        key={`${kf.frame_idx}-${kf.time_sec}`}
                        className="flex items-center justify-between rounded border border-border bg-bg px-2 py-1 font-mono text-[10px] tabular-nums text-fg-secondary"
                      >
                        <span>
                          {formatTimecode(kf.time_sec)} · ({kf.cx.toFixed(2)}, {kf.cy.toFixed(2)})
                        </span>
                        <button
                          type="button"
                          disabled={segment.manual_keyframes.length <= 1}
                          onClick={() =>
                            onUpdateSegment(segment.segment_id, {
                              manual_keyframes: segment.manual_keyframes.filter(
                                (item) => item !== kf,
                              ),
                            })
                          }
                          aria-label={`Remove keyframe at ${formatTimecode(kf.time_sec)}`}
                          className="text-fg-muted hover:text-status-error disabled:opacity-30"
                        >
                          <Trash2 className="h-3 w-3" aria-hidden="true" />
                        </button>
                      </div>
                    ))}
                  </div>
                </div>
              </div>
            )}

            {/* Smoothing Preset Override */}
            <div className="space-y-1.5">
              <p className="text-[11px] font-medium uppercase tracking-wider text-fg-muted">
                Camera Smoothing
              </p>
              <div className="grid grid-cols-3 gap-1">
                {SMOOTHING_PRESETS.map((preset) => (
                  <button
                    key={preset}
                    type="button"
                    onClick={() =>
                      onUpdateSegment(segment.segment_id, { smoothing_preset: preset })
                    }
                    aria-pressed={segment.smoothing_preset === preset}
                    className={cn(
                      "rounded-md border py-1 text-[10px] font-medium transition-colors",
                      segment.smoothing_preset === preset
                        ? "border-accent bg-accent/20 text-fg"
                        : "border-border-strong bg-surface-elevated text-fg-muted hover:text-fg",
                    )}
                  >
                    {preset}
                  </button>
                ))}
              </div>
            </div>
          </>
        )}
      </div>

      {/* Sticky Save + Primary Render Footer */}
      <div className="border-t border-border p-3 space-y-2 bg-surface">
        <div className="flex items-center justify-between text-[11px] text-fg-muted">
          <span className="font-mono tabular-nums">EDL v{plan?.edl_version ?? 1}</span>
          <span>{dirty ? "Unsaved changes" : "Saved"}</span>
        </div>
        <button
          type="button"
          disabled={!dirty || isSaving || splitInvalid}
          onClick={() => void onSave()}
          className="flex w-full items-center justify-center gap-1.5 rounded-md border border-border-strong bg-surface-elevated px-3 py-2 text-xs font-medium text-fg hover:bg-white/10 disabled:opacity-40 transition-colors"
        >
          <Save className="h-3.5 w-3.5" aria-hidden="true" />
          {isSaving ? "Saving EDL..." : "Save EDL Draft"}
        </button>
        <button
          type="button"
          disabled={!plan || isRendering || isSaving || splitInvalid}
          onClick={() => void onRender()}
          className="flex w-full items-center justify-center gap-1.5 rounded-md bg-accent px-3 py-2 text-xs font-medium text-accent-fg hover:bg-accent-hover disabled:opacity-50 transition-colors"
        >
          <Film className="h-3.5 w-3.5" aria-hidden="true" />
          {isRendering
            ? "Starting Render..."
            : isCompletedJob
              ? "Re-Render 9:16 MP4"
              : "Render 9:16 MP4"}
        </button>
      </div>
    </aside>
  );
}
