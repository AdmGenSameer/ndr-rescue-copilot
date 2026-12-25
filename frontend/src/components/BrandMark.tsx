interface BrandMarkProps {
  className?: string;
}

/**
 * Dellivery geometric brand mark ("Waybill Wing D" on a 48x48 grid).
 * Uses currentColor and defaults to deep teal (#0F6E6E).
 */
export function BrandMark({ className = "size-7" }: BrandMarkProps) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 48 48"
      fill="none"
      aria-hidden="true"
      className={`shrink-0 text-[#0F6E6E] ${className}`}
    >
      <path
        fill="currentColor"
        d="M6 6H26.5C36.165 6 43 12.835 43 22V23.5H33V22C33 17.858 29.866 15 25.5 15H16V33H24.5L19.5 42H6V6Z"
      />
      <path
        fill="currentColor"
        d="M30 29H42.5L34.5 42H24.5L30 29Z"
      />
    </svg>
  );
}
