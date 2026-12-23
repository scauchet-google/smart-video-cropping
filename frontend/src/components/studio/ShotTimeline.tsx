import { Check, Combine, Filter, Scissors } from "lucide-react";
import type { ShotDecision } from "@/api/schemas";
import { FramingModePill } from "@/components/common/StatusPill";
import { cn } from "@/lib/utils";
import { formatTimecode } from "@/lib/videoSync";

export interface ShotTimelineProps {
  segments: readonly ShotDecision[];
  selectedSegmentId: string | null;
  currentTime: number;
  duration: number;
  signedThumbnails: Record<string, string>;
  needsReviewOnly: boolean;
  canSplit: boolean;
  canMerge: boolean;
  onSelectSegment: (segment: ShotDecision) => void;
  onSeek: (timeSec: number) => void;
  onToggleNeedsReview: () => void;
  onSplit: () => void;
  onMerge: () => void;
}

export function ShotTimeline({
  segments,
  selectedSegmentId,
  currentTime,
  duration,
  signedThumbnails,
  needsReviewOnly,
  canSplit,
  canMerge,
  onSelectSegment,
  onSeek,
  onToggleNeedsReview,
  onSplit,
  onMerge,
}: ShotTimelineProps) {
  const flaggedCount = segments.filter((s) => s.needs_review && !s.reviewed).length;
  const visibleSegments = needsReviewOnly
    ? segments.filter((s) => s.needs_review && !s.reviewed)
    : segments;

  const safeDuration = duration > 0 ? duration : segments[segments.length - 1]?.end_time || 1;
  const playheadPct = Math.min(100, Math.max(0, (currentTime / safeDuration) * 100));

  const handleRulerClick = (e: React.MouseEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    if (rect.width <= 0) return;
    const ratio = Math.min(1, Math.max(0, (e.clientX - rect.left) / rect.width));
    onSeek(ratio * safeDuration);
  };

  return (
    <div className="flex flex-col border-t border-border bg-surface shrink-0 h-[176px]">
      {/* Timeline Action Bar */}
      <div className="flex items-center justify-between gap-2 px-3 py-1.5 border-b border-border">
        <div className="flex items-center gap-2.5 text-xs">
          <span className="font-medium text-fg-secondary tabular-nums">
            {segments.length} {segments.length === 1 ? "Shot" : "Shots"}
          </span>
          <button
            type="button"
            onClick={onToggleNeedsReview}
            aria-pressed={needsReviewOnly}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-medium transition-colors",
              needsReviewOnly
                ? "border-status-warning/50 bg-status-warning/15 text-status-warning"
                : flaggedCount > 0
                  ? "border-border-strong bg-surface-elevated text-status-warning hover:bg-white/5"
                  : "border-border-strong bg-surface-elevated text-fg-muted hover:text-fg",
            )}
          >
            <Filter className="h-3 w-3" aria-hidden="true" />
            Needs Review
            <span className="font-mono tabular-nums">({flaggedCount})</span>
          </button>
        </div>

        <div className="flex items-center gap-1.5">
          <button
            type="button"
            disabled={!canSplit}
            onClick={onSplit}
            title="Split active shot at playhead (S)"
            className="inline-flex items-center gap-1.5 rounded-md border border-border-strong bg-surface-elevated px-2.5 py-1 text-[11px] font-medium text-fg hover:bg-white/10 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
          >
            <Scissors className="h-3 w-3" aria-hidden="true" />
            Split Shot
            <kbd className="rounded border border-border-strong bg-bg px-1 font-mono text-[10px] text-fg-muted">
              S
            </kbd>
          </button>
          <button
            type="button"
            disabled={!canMerge}
            onClick={onMerge}
            title="Merge selected shot with next shot"
            className="inline-flex items-center gap-1.5 rounded-md border border-border-strong bg-surface-elevated px-2.5 py-1 text-[11px] font-medium text-fg hover:bg-white/10 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
          >
            <Combine className="h-3 w-3" aria-hidden="true" />
            Merge
          </button>
        </div>
      </div>

      {/* Scrubbable Master Playhead Track (#eb5757 broadcast tally) */}
      <div className="px-3 pt-2 pb-1">
        <div
          role="slider"
          tabIndex={0}
          aria-label="Shot timeline scrubber"
          aria-valuemin={0}
          aria-valuemax={Math.round(safeDuration * 10) / 10}
          aria-valuenow={Math.round(currentTime * 10) / 10}
          onClick={handleRulerClick}
          onKeyDown={(e) => {
            if (e.key === "ArrowLeft") onSeek(Math.max(0, currentTime - 1));
            if (e.key === "ArrowRight") onSeek(Math.min(safeDuration, currentTime + 1));
          }}
          className="relative h-5 w-full rounded-sm border border-border bg-bg cursor-pointer overflow-hidden flex"
        >
          {segments.map((seg) => {
            const widthPct = Math.max(0.5, ((seg.end_time - seg.start_time) / safeDuration) * 100);
            const isSelected = seg.segment_id === selectedSegmentId;
            const isFlagged = seg.needs_review && !seg.reviewed;
            return (
              <div
                key={seg.segment_id}
                style={{ width: `${widthPct}%` }}
                className={cn(
                  "h-full border-r border-bg transition-colors",
                  isSelected
                    ? "bg-accent/45"
                    : isFlagged
                      ? "bg-status-warning/25"
                      : "bg-surface-elevated hover:bg-white/10",
                )}
              />
            );
          })}
          <div
            style={{ left: `${playheadPct}%` }}
            className="pointer-events-none absolute top-0 bottom-0 w-0.5 bg-status-error"
          />
        </div>
      </div>

      {/* Horizontal Shot Thumbnail Strip */}
      <div className="flex-1 min-h-0 flex items-stretch gap-2 overflow-x-auto custom-scrollbar px-3 pb-2 pt-1">
        {visibleSegments.length === 0 ? (
          <div className="flex flex-1 items-center justify-center text-xs text-fg-muted">
            {needsReviewOnly
              ? "All flagged shots have been reviewed."
              : "No shots detected in this EDL."}
          </div>
        ) : (
          visibleSegments.map((seg, idx) => {
            const isSelected = seg.segment_id === selectedSegmentId;
            const thumb = signedThumbnails[seg.shot_id];
            const isFlagged = seg.needs_review && !seg.reviewed;

            return (
              <button
                key={seg.segment_id}
                type="button"
                onClick={() => onSelectSegment(seg)}
                className={cn(
                  "relative flex w-44 shrink-0 flex-col justify-between rounded-md border p-1.5 text-left transition-colors focus-visible:outline-2 focus-visible:outline-accent",
                  isSelected
                    ? "border-accent bg-surface-elevated"
                    : "border-border bg-bg hover:border-border-strong hover:bg-surface-elevated/60",
                )}
              >
                {isFlagged && (
                  <span
                    className="absolute inset-x-0 top-0 h-0.5 rounded-t-md bg-status-warning"
                    aria-hidden="true"
                  />
                )}
                <div className="flex items-center gap-2 min-w-0">
                  <div className="h-10 w-16 shrink-0 rounded-sm border border-border bg-surface overflow-hidden flex items-center justify-center">
                    {thumb ? (
                      <img
                        src={thumb}
                        alt={`Keyframe for ${seg.shot_id}`}
                        loading="lazy"
                        className="h-full w-full object-cover"
                      />
                    ) : (
                      <span className="font-mono text-[10px] text-fg-muted">#{idx + 1}</span>
                    )}
                  </div>
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex items-center justify-between gap-1">
                      <span className="truncate font-mono text-[11px] font-medium text-fg">
                        {seg.shot_id}
                      </span>
                      {seg.reviewed && (
                        <Check
                          className="h-3.5 w-3.5 shrink-0 text-status-success"
                          aria-label="Reviewed"
                        />
                      )}
                    </div>
                    <p className="font-mono text-[10px] tabular-nums text-fg-muted">
                      {formatTimecode(seg.start_time)}–{formatTimecode(seg.end_time)}
                    </p>
                  </div>
                </div>
                <div className="flex items-center justify-between gap-1 pt-1">
                  <FramingModePill mode={seg.framing_mode} />
                  {seg.primary_track_id !== null && (
                    <span className="font-mono text-[10px] tabular-nums text-track-primary">
                      #{seg.primary_track_id}
                    </span>
                  )}
                </div>
              </button>
            );
          })
        )}
      </div>
    </div>
  );
}
