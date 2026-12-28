import { useId } from "react";

interface BrandLogoProps {
  className?: string;
}

export function BrandLogo({ className = "h-7 w-7 shrink-0" }: BrandLogoProps) {
  const id = useId();
  const bgId = `${id}-bg`;
  const rimId = `${id}-rim`;
  const vId = `${id}-v`;
  const hId = `${id}-h`;

  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 32 32"
      fill="none"
      aria-hidden="true"
      focusable="false"
      className={className}
    >
      <defs>
        <linearGradient id={bgId} x1="2" y1="0" x2="30" y2="32" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#2b315e" />
          <stop offset="52%" stopColor="#14162b" />
          <stop offset="100%" stopColor="#080910" />
        </linearGradient>
        <linearGradient id={rimId} x1="0" y1="0" x2="32" y2="32" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#83dcdc" stopOpacity="0.8" />
          <stop offset="50%" stopColor="#5e6ad2" stopOpacity="0.9" />
          <stop offset="100%" stopColor="#f79ce0" stopOpacity="0.7" />
        </linearGradient>
        <linearGradient id={vId} x1="10" y1="3.5" x2="22" y2="28.5" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#83dcdc" />
          <stop offset="50%" stopColor="#6b78ef" />
          <stop offset="100%" stopColor="#f79ce0" />
        </linearGradient>
        <linearGradient id={hId} x1="3" y1="16" x2="29" y2="16" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#5e6ad2" stopOpacity="0.28" />
          <stop offset="50%" stopColor="#5e6ad2" stopOpacity="0.65" />
          <stop offset="100%" stopColor="#5e6ad2" stopOpacity="0.28" />
        </linearGradient>
      </defs>
      <rect
        x="0.75"
        y="0.75"
        width="30.5"
        height="30.5"
        rx="7.25"
        fill={`url(#${bgId})`}
        stroke={`url(#${rimId})`}
        strokeWidth="1.5"
      />
      <rect
        x="3.5"
        y="10"
        width="25"
        height="12"
        rx="2"
        fill={`url(#${hId})`}
        stroke="#9aa5ff"
        strokeOpacity="0.58"
        strokeWidth="1.25"
      />
      <rect x="9.5" y="3.75" width="13" height="24.5" rx="2.25" fill={`url(#${vId})`} />
      <rect x="11.75" y="6" width="8.5" height="20" rx="1.15" fill="#0c0e1a" />
      <path
        d="M16 10.6C16.55 14.1 17.75 15.45 20.1 16C17.75 16.55 16.55 17.9 16 21.4C15.45 17.9 14.25 16.55 11.9 16C14.25 15.45 15.45 14.1 16 10.6Z"
        fill="#f7f8f8"
      />
    </svg>
  );
}
