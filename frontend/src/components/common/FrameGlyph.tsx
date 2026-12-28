interface FrameGlyphProps {
  offset?: boolean;
  className?: string;
}

export function FrameGlyph({
  offset = false,
  className = "h-10 w-20 text-fg-muted",
}: FrameGlyphProps) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 80 40"
      fill="none"
      aria-hidden="true"
      focusable="false"
      className={className}
    >
      <rect
        x="4"
        y="4.5"
        width="56"
        height="31.5"
        rx="3"
        stroke="rgba(247, 248, 248, 0.24)"
        strokeWidth="1.5"
      />
      <rect
        x={offset ? 49 : 21}
        y="0.5"
        width="22"
        height="39"
        rx="2.5"
        stroke="currentColor"
        strokeWidth="1.5"
      />
    </svg>
  );
}
