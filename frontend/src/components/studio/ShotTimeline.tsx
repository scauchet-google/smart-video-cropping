import { Check, Combine, Scissors } from "lucide-react";
import { useEffect, useMemo, useRef } from "react";
import type { ShotDecision, ShotThumbnailTile, SignedContactSheet } from "@/api/schemas";
import { FramingModePill } from "@/components/common/StatusPill";
import { formatShotTitle } from "@/lib/labels";
import { cn } from "@/lib/utils";
import { findActiveKeyframeIndex, formatTimecode } from "@/lib/videoSync";

const MANUAL_SCROLL_PAUSE_MS = 4000;
const RAPID_STEP_WINDOW_MS = 200;

export interface ShotTimelineProps {
  segments: readonly ShotDecision[];
  selectedSegmentId: string | null;
  currentTime: number;
  duration: number;
  signedThumbnails: Record<string, string>;
  thumbnailSheets?: readonly SignedContactSheet[];
  shotThumbnailTiles?: Readonly<Record<string, ShotThumbnailTile>>;
  needsReviewOnly: boolean;
  flaggedFirst?: boolean;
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
  thumbnailSheets = [],
  shotThumbnailTiles = {},
  needsReviewOnly,
  flaggedFirst = false,
  canSplit,
  canMerge,
  onSelectSegment,
  onSeek,
  onToggleNeedsReview,
  onSplit,
  onMerge,
}: ShotTimelineProps) {
  const cardRefs = useRef<Map<string, HTMLButtonElement>>(new Map());
  const manualScrollUntilRef = useRef(0);
  const lastSelectionScrollMsRef = useRef(0);

  const originalIndexBySegmentId = useMemo(
    () => new Map(segments.map((seg, idx) => [seg.segment_id, idx])),
    [segments],
  );

  const sheetByIndex = useMemo(
    () => new Map(thumbnailSheets.map((sheet) => [sheet.sheet_index, sheet])),
    [thumbnailSheets],
  );

  const unreviewedFlaggedCount = useMemo(
    () => segments.filter((s) => s.needs_review && !s.reviewed).length,
    [segments],
  );

  const visibleSegments = useMemo(() => {
    if (needsReviewOnly) {
      return segments.filter((s) => s.needs_review);
    }
    if (flaggedFirst) {
      const flagged = segments.filter((s) => s.needs_review);
      const rest = segments.filter((s) => !s.needs_review);
      return [...flagged, ...rest];
    }
    return segments;
  }, [flaggedFirst, needsReviewOnly, segments]);

  const selectedSegment = useMemo(
    () => segments.find((s) => s.segment_id === selectedSegmentId) ?? null,
    [segments, selectedSegmentId],
  );

  const manualKeyframes = useMemo(() => {
    if (!selectedSegment || selectedSegment.framing_mode !== "MANUAL_CROP") return [];
    return [...selectedSegment.manual_keyframes].sort((a, b) => a.time_sec - b.time_sec);
  }, [selectedSegment]);

  const activeKeyframeIndex = useMemo(
    () => findActiveKeyframeIndex(manualKeyframes, currentTime),
    [currentTime, manualKeyframes],
  );

  const pauseAutoScroll = () => {
    manualScrollUntilRef.current = Date.now() + MANUAL_SCROLL_PAUSE_MS;
  };

  // Auto-scroll strip to keep selected shot card visible unless user recently scrolled manually.
  useEffect(() => {
    if (!selectedSegmentId) return;
    if (!visibleSegments.some((seg) => seg.segment_id === selectedSegmentId)) return;
    const now = Date.now();
    if (now < manualScrollUntilRef.current) return;
    const card = cardRefs.current.get(selectedSegmentId);
    if (!card || typeof card.scrollIntoView !== "function") return;

    const prefersReducedMotion =
      typeof window !== "undefined" &&
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const isRapidStep = now - lastSelectionScrollMsRef.current < RAPID_STEP_WINDOW_MS;
    lastSelectionScrollMsRef.current = now;

    card.scrollIntoView({
      block: "nearest",
      inline: "nearest",
      behavior: prefersReducedMotion || isRapidStep ? "auto" : "smooth",
    });
  }, [selectedSegmentId, visibleSegments]);

  const safeDuration = duration > 0 ? duration : segments[segments.length - 1]?.end_time || 1;
  const playheadPct = Math.min(100, Math.max(0, (currentTime / safeDuration) * 100));

  const handleRulerClick = (e: React.MouseEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    if (rect.width <= 0) return;
    const ratio = Math.min(1, Math.max(0, (e.clientX - rect.left) / rect.width));
    onSeek(ratio * safeDuration);
  };

  return (
    <div className="flex flex-col border-t border-border bg-surface shrink-0 h-[188px]">
      {/* Timeline Action Bar */}
      <div className="flex items-center justify-between gap-2 px-3 py-1.5 border-b border-border">
        <div className="flex items-center gap-2 text-xs">
          <fieldset
            aria-label="Shot strip filter"
            className="inline-flex items-center rounded-md border border-border-strong bg-bg p-0.5 m-0"
          >
            <button
              type="button"
              onClick={() => {
                if (!needsReviewOnly) onToggleNeedsReview();
              }}
              aria-pressed={needsReviewOnly}
              className={cn(
                "inline-flex h-7 min-h-7 items-center gap-1.5 rounded px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-accent",
                needsReviewOnly
                  ? "bg-status-warning/20 text-status-warning"
                  : unreviewedFlaggedCount > 0
                    ? "text-status-warning hover:bg-surface-elevated"
                    : "text-fg-muted hover:text-fg",
              )}
            >
              <span>Flagged</span>
              <span className="font-mono text-xs tabular-nums">({unreviewedFlaggedCount})</span>
            </button>
            <button
              type="button"
              onClick={() => {
                if (needsReviewOnly) onToggleNeedsReview();
              }}
              aria-pressed={!needsReviewOnly}
              className={cn(
                "inline-flex h-7 min-h-7 items-center gap-1.5 rounded px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-accent",
                !needsReviewOnly ? "bg-surface-elevated text-fg" : "text-fg-muted hover:text-fg",
              )}
            >
              <span>All shots</span>
              <span className="font-mono text-xs tabular-nums">({segments.length})</span>
            </button>
          </fieldset>
        </div>

        <div className="flex items-center gap-1.5">
          <button
            type="button"
            disabled={!canSplit}
            onClick={onSplit}
            title="Split active shot at playhead (S)"
            className="inline-flex h-7 min-h-7 items-center gap-1.5 rounded-md border border-border-strong bg-surface-elevated px-2.5 text-xs font-medium text-fg hover:bg-white/10 disabled:opacity-40 disabled:cursor-not-allowed transition-colors focus-visible:outline-2 focus-visible:outline-accent"
          >
            <Scissors className="h-3.5 w-3.5" aria-hidden="true" />
            Split shot
            <kbd className="rounded border border-border-strong bg-bg px-1 font-mono text-xs text-fg-muted">
              S
            </kbd>
          </button>
          <button
            type="button"
            disabled={!canMerge}
            onClick={onMerge}
            title="Merge selected shot with next shot"
            className="inline-flex h-7 min-h-7 items-center gap-1.5 rounded-md border border-border-strong bg-surface-elevated px-2.5 text-xs font-medium text-fg hover:bg-white/10 disabled:opacity-40 disabled:cursor-not-allowed transition-colors focus-visible:outline-2 focus-visible:outline-accent"
          >
            <Combine className="h-3.5 w-3.5" aria-hidden="true" />
            Merge
          </button>
        </div>
      </div>

      {/* Scrubbable Master Playhead Track (#eb5757 broadcast tally) + Manual Keyframe Markers */}
      <div className="px-3 pt-2 pb-1">
        <div
          role="slider"
          tabIndex={0}
          data-timeline-ruler="true"
          aria-label="Shot timeline scrubber"
          aria-valuemin={0}
          aria-valuemax={Math.round(safeDuration * 10) / 10}
          aria-valuenow={Math.round(currentTime * 10) / 10}
          onClick={handleRulerClick}
          onKeyDown={(e) => {
            if (e.key === "ArrowLeft") {
              e.preventDefault();
              e.stopPropagation();
              e.nativeEvent.stopPropagation();
              onSeek(Math.max(0, currentTime - 1));
            } else if (e.key === "ArrowRight") {
              e.preventDefault();
              e.stopPropagation();
              e.nativeEvent.stopPropagation();
              onSeek(Math.min(safeDuration, currentTime + 1));
            }
          }}
          className="relative h-6 w-full rounded-sm border border-border bg-bg cursor-pointer flex focus-visible:outline-2 focus-visible:outline-accent"
        >
          <div className="absolute inset-0 flex overflow-hidden rounded-sm">
            {segments.map((seg) => {
              const widthPct = Math.max(
                0.5,
                ((seg.end_time - seg.start_time) / safeDuration) * 100,
              );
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
          </div>

          {manualKeyframes.map((kf, idx) => {
            const leftPct = Math.min(100, Math.max(0, (kf.time_sec / safeDuration) * 100));
            const isActiveKf = idx === activeKeyframeIndex;
            return (
              <button
                key={`${kf.frame_idx}-${kf.time_sec}`}
                type="button"
                data-keyframe-marker="true"
                aria-label={`Keyframe ${idx + 1} at ${formatTimecode(kf.time_sec)}`}
                title={`Keyframe ${idx + 1} · ${formatTimecode(kf.time_sec)}`}
                style={{ left: `${leftPct}%` }}
                onClick={(e) => {
                  e.stopPropagation();
                  onSeek(kf.time_sec);
                }}
                className="absolute top-1/2 z-10 inline-flex h-6 w-6 min-h-6 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full focus-visible:outline-2 focus-visible:outline-accent"
              >
                <span
                  aria-hidden="true"
                  className={cn(
                    "block h-2.5 w-2.5 rotate-45 border transition-transform",
                    isActiveKf
                      ? "scale-110 border-bg bg-track-primary"
                      : "border-bg bg-fg hover:bg-track-primary",
                  )}
                />
              </button>
            );
          })}

          <div
            style={{ left: `${playheadPct}%` }}
            className="pointer-events-none absolute top-0 bottom-0 z-20 w-0.5 bg-status-error"
          />
        </div>
      </div>

      {/* Horizontal Shot Thumbnail Strip */}
      <div
        onWheel={pauseAutoScroll}
        onTouchStart={pauseAutoScroll}
        onTouchMove={pauseAutoScroll}
        onPointerDown={(e) => {
          if (!(e.target instanceof HTMLElement && e.target.closest("button[data-shot-card]"))) {
            pauseAutoScroll();
          }
        }}
        onPointerMove={(e) => {
          if (
            e.buttons !== 0 &&
            !(e.target instanceof HTMLElement && e.target.closest("button[data-shot-card]"))
          ) {
            pauseAutoScroll();
          }
        }}
        className="flex-1 min-h-0 flex items-stretch gap-2 overflow-x-auto custom-scrollbar px-3 pb-2 pt-1"
      >
        {visibleSegments.length === 0 ? (
          <div className="flex flex-1 items-center justify-center text-xs text-fg-muted">
            {needsReviewOnly ? "No flagged shots." : "No shots found."}
          </div>
        ) : (
          visibleSegments.map((seg) => {
            const isSelected = seg.segment_id === selectedSegmentId;
            const originalIdx = originalIndexBySegmentId.get(seg.segment_id);
            const shotTitle = formatShotTitle(seg.shot_id, originalIdx);
            const tile = shotThumbnailTiles[seg.shot_id];
            const sheet = tile ? sheetByIndex.get(tile.sheet_index) : undefined;
            const fallbackThumb = signedThumbnails[seg.shot_id];
            const isFlagged = seg.needs_review && !seg.reviewed;

            const tilePosX =
              tile && sheet && sheet.columns > 1 ? (tile.col / (sheet.columns - 1)) * 100 : 0;
            const tilePosY =
              tile && sheet && sheet.rows > 1 ? (tile.row / (sheet.rows - 1)) * 100 : 0;

            return (
              <button
                key={seg.segment_id}
                ref={(el) => {
                  if (el) cardRefs.current.set(seg.segment_id, el);
                  else cardRefs.current.delete(seg.segment_id);
                }}
                type="button"
                data-shot-card="true"
                onClick={() => onSelectSegment(seg)}
                className={cn(
                  "relative flex w-48 shrink-0 flex-col justify-between rounded-md border p-1.5 text-left transition-colors focus-visible:outline-2 focus-visible:outline-accent",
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
                  <div className="h-9 w-16 shrink-0 rounded-sm border border-border bg-surface overflow-hidden flex items-center justify-center">
                    {tile && sheet ? (
                      <div
                        role="img"
                        aria-label={`${shotTitle} thumbnail`}
                        style={{
                          backgroundImage: `url("${sheet.url}")`,
                          backgroundSize: `${sheet.columns * 100}% ${sheet.rows * 100}%`,
                          backgroundPosition: `${tilePosX}% ${tilePosY}%`,
                          backgroundRepeat: "no-repeat",
                        }}
                        className="h-full w-full"
                      />
                    ) : fallbackThumb ? (
                      <img
                        src={fallbackThumb}
                        alt={`${shotTitle} thumbnail`}
                        loading="lazy"
                        className="h-full w-full object-cover"
                      />
                    ) : (
                      <span className="px-1 text-center font-mono text-xs font-medium text-fg-muted">
                        {shotTitle}
                      </span>
                    )}
                  </div>
                  <div className="min-w-0 flex-1 space-y-0.5">
                    <div className="flex items-center justify-between gap-1">
                      <span className="truncate text-[13px] font-medium text-fg">{shotTitle}</span>
                      {seg.reviewed && (
                        <Check
                          className="h-3.5 w-3.5 shrink-0 text-status-success"
                          aria-label="Reviewed"
                        />
                      )}
                    </div>
                    <p className="font-mono text-[11px] tabular-nums text-fg-muted">
                      {formatTimecode(seg.start_time)}–{formatTimecode(seg.end_time)}
                    </p>
                  </div>
                </div>
                <div className="flex items-center justify-between gap-1 pt-1">
                  <FramingModePill mode={seg.framing_mode} />
                  {seg.primary_track_id !== null && (
                    <span className="font-mono text-xs tabular-nums text-track-primary">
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
