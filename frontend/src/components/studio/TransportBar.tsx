import {
  ChevronLeft,
  ChevronRight,
  Eye,
  Pause,
  Play,
  Repeat,
  Shield,
  SkipBack,
  SkipForward,
  Volume2,
  VolumeX,
} from "lucide-react";
import type { CSSProperties } from "react";
import { cn } from "@/lib/utils";
import { formatTimecode } from "@/lib/videoSync";

const PLAYBACK_RATES = [0.5, 1, 1.5, 2] as const;

export interface TransportBarProps {
  isPlaying: boolean;
  currentTime: number;
  duration: number;
  hasAudio: boolean;
  muted: boolean;
  volume: number;
  playbackRate: number;
  loopShot: boolean;
  showSafeZones: boolean;
  showTracks: boolean;
  onTogglePlay: () => void;
  onSeek: (timeSec: number) => void;
  onStepFrame: (deltaFrames: number) => void;
  onStepShot: (deltaShots: number) => void;
  onToggleMute: () => void;
  onVolumeChange: (volume: number) => void;
  onRateChange: (rate: number) => void;
  onToggleLoopShot: () => void;
  onToggleSafeZones: () => void;
  onToggleTracks: () => void;
}

export function TransportBar({
  isPlaying,
  currentTime,
  duration,
  hasAudio,
  muted,
  volume,
  playbackRate,
  loopShot,
  showSafeZones,
  showTracks,
  onTogglePlay,
  onSeek,
  onStepFrame,
  onStepShot,
  onToggleMute,
  onVolumeChange,
  onRateChange,
  onToggleLoopShot,
  onToggleSafeZones,
  onToggleTracks,
}: TransportBarProps) {
  const safeDuration = duration > 0 ? duration : 1;
  const clampedTime = Math.min(currentTime, safeDuration);
  const scrubPct = Math.max(0, Math.min(100, (clampedTime / safeDuration) * 100));
  const effectiveVolume = !hasAudio || muted ? 0 : volume;
  const volumePct = Math.max(0, Math.min(100, effectiveVolume * 100));
  const displayRates: number[] = PLAYBACK_RATES.includes(
    playbackRate as (typeof PLAYBACK_RATES)[number],
  )
    ? [...PLAYBACK_RATES]
    : [...PLAYBACK_RATES, playbackRate].sort((a, b) => a - b);

  return (
    <div className="flex flex-wrap items-center gap-2 border-t border-border bg-surface px-3 py-1.5 shrink-0">
      {/* Playback Controls */}
      <div className="flex items-center gap-1">
        <button
          type="button"
          onClick={() => onStepShot(-1)}
          aria-label="Previous shot"
          title="Previous shot (Up)"
          className="inline-flex h-7 w-7 min-h-7 items-center justify-center rounded-md text-fg-secondary hover:bg-surface-elevated hover:text-fg focus-visible:outline-2 focus-visible:outline-accent"
        >
          <SkipBack className="h-3.5 w-3.5" aria-hidden="true" />
        </button>
        <button
          type="button"
          onClick={() => onStepFrame(-1)}
          aria-label="Previous frame"
          title="Previous frame (Left · J steps back)"
          className="inline-flex h-7 w-7 min-h-7 items-center justify-center rounded-md text-fg-secondary hover:bg-surface-elevated hover:text-fg focus-visible:outline-2 focus-visible:outline-accent"
        >
          <ChevronLeft className="h-4 w-4" aria-hidden="true" />
        </button>
        <button
          type="button"
          onClick={onTogglePlay}
          aria-label={isPlaying ? "Pause" : "Play"}
          title={isPlaying ? "Pause (Space / K)" : "Play (Space / L)"}
          className="inline-flex h-7 w-7 min-h-7 items-center justify-center rounded-md bg-accent text-accent-fg hover:bg-accent-hover focus-visible:outline-2 focus-visible:outline-accent"
        >
          {isPlaying ? (
            <Pause className="h-3.5 w-3.5" aria-hidden="true" />
          ) : (
            <Play className="h-3.5 w-3.5 translate-x-[0.5px]" aria-hidden="true" />
          )}
        </button>
        <button
          type="button"
          onClick={() => onStepFrame(1)}
          aria-label="Next frame"
          title="Next frame (Right)"
          className="inline-flex h-7 w-7 min-h-7 items-center justify-center rounded-md text-fg-secondary hover:bg-surface-elevated hover:text-fg focus-visible:outline-2 focus-visible:outline-accent"
        >
          <ChevronRight className="h-4 w-4" aria-hidden="true" />
        </button>
        <button
          type="button"
          onClick={() => onStepShot(1)}
          aria-label="Next shot"
          title="Next shot (Down)"
          className="inline-flex h-7 w-7 min-h-7 items-center justify-center rounded-md text-fg-secondary hover:bg-surface-elevated hover:text-fg focus-visible:outline-2 focus-visible:outline-accent"
        >
          <SkipForward className="h-3.5 w-3.5" aria-hidden="true" />
        </button>
      </div>

      {/* Timecode & Native Scrubber */}
      <div className="flex flex-1 items-center gap-2 min-w-[140px]">
        <span className="font-mono text-xs tabular-nums text-fg shrink-0">
          {formatTimecode(currentTime)}
        </span>
        <input
          type="range"
          min={0}
          max={safeDuration}
          step={0.01}
          value={clampedTime}
          aria-label="Video timeline position"
          aria-valuetext={`${formatTimecode(currentTime)} of ${formatTimecode(duration)}`}
          onChange={(e) => onSeek(Number.parseFloat(e.target.value))}
          style={{ "--range-pct": `${scrubPct}%` } as CSSProperties}
          className="flex-1"
        />
        <span className="font-mono text-xs tabular-nums text-fg-muted shrink-0">
          {formatTimecode(duration)}
        </span>
      </div>

      {/* Speed Selector (reflects J/K/L shuttle speeds) */}
      <fieldset
        title="Playback speed (J back · K pause · L faster)"
        className="flex items-center rounded-md border border-border-strong bg-bg p-0.5 m-0"
      >
        <legend className="sr-only">Playback speed</legend>
        {displayRates.map((rate) => {
          const isActive = playbackRate === rate;
          const isBoosted = isActive && rate > 1;
          return (
            <button
              key={rate}
              type="button"
              onClick={() => onRateChange(rate)}
              aria-pressed={isActive}
              className={cn(
                "inline-flex h-7 min-h-7 items-center justify-center rounded px-2 font-mono text-xs tabular-nums transition-colors focus-visible:outline-2 focus-visible:outline-accent",
                isBoosted
                  ? "bg-accent/25 text-fg font-medium"
                  : isActive
                    ? "bg-surface-elevated text-fg"
                    : "text-fg-muted hover:text-fg",
              )}
            >
              {rate}x
            </button>
          );
        })}
      </fieldset>

      {/* Audio Mute & Native Volume Slider */}
      <div className="flex items-center gap-1.5">
        <button
          type="button"
          disabled={!hasAudio}
          onClick={onToggleMute}
          aria-label={!hasAudio ? "No audio track" : muted ? "Unmute audio" : "Mute audio"}
          title={!hasAudio ? "No audio track" : muted ? "Unmute (M)" : "Mute (M)"}
          className={cn(
            "inline-flex h-7 w-7 min-h-7 items-center justify-center rounded-md transition-colors focus-visible:outline-2 focus-visible:outline-accent",
            !hasAudio
              ? "text-fg-subtle cursor-not-allowed"
              : muted
                ? "text-fg-muted hover:bg-surface-elevated hover:text-fg"
                : "text-fg bg-surface-elevated",
          )}
        >
          {!hasAudio || muted || volume === 0 ? (
            <VolumeX className="h-3.5 w-3.5" aria-hidden="true" />
          ) : (
            <Volume2 className="h-3.5 w-3.5" aria-hidden="true" />
          )}
        </button>
        <input
          type="range"
          min={0}
          max={1}
          step={0.05}
          disabled={!hasAudio}
          value={effectiveVolume}
          aria-label="Audio volume"
          onChange={(e) => onVolumeChange(Number.parseFloat(e.target.value))}
          style={{ "--range-pct": `${volumePct}%` } as CSSProperties}
          className="w-14 disabled:opacity-40"
        />
      </div>

      {/* Loop, Safe Zones & Tracks Toggles */}
      <div className="flex items-center gap-1 border-l border-border pl-2">
        <button
          type="button"
          onClick={onToggleLoopShot}
          aria-pressed={loopShot}
          title="Loop active shot"
          className={cn(
            "inline-flex h-7 min-h-7 items-center gap-1.5 rounded-md border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-accent",
            loopShot
              ? "border-accent bg-accent/15 text-fg"
              : "border-border-strong bg-surface-elevated text-fg-muted hover:text-fg",
          )}
        >
          <Repeat className="h-3.5 w-3.5" aria-hidden="true" />
          Loop
        </button>
        <button
          type="button"
          onClick={onToggleSafeZones}
          aria-pressed={showSafeZones}
          title="Show social app safe-zone guides"
          className={cn(
            "inline-flex h-7 min-h-7 items-center gap-1.5 rounded-md border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-accent",
            showSafeZones
              ? "border-status-warning/60 bg-status-warning/15 text-status-warning"
              : "border-border-strong bg-surface-elevated text-fg-muted hover:text-fg",
          )}
        >
          <Shield className="h-3.5 w-3.5" aria-hidden="true" />
          Safe zones
        </button>
        <button
          type="button"
          onClick={onToggleTracks}
          aria-pressed={showTracks}
          title="Show detected subject boxes"
          className={cn(
            "inline-flex h-7 min-h-7 items-center gap-1.5 rounded-md border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-accent",
            showTracks
              ? "border-track-primary/60 bg-track-primary/15 text-track-primary"
              : "border-border-strong bg-surface-elevated text-fg-muted hover:text-fg",
          )}
        >
          <Eye className="h-3.5 w-3.5" aria-hidden="true" />
          Tracks
        </button>
      </div>
    </div>
  );
}
