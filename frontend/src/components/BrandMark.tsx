interface BrandMarkProps {
  className?: string;
}

/**
 * Geometric Dellivery NDR Rescue logo mark.
 * Combines a clean "D" parcel frame with a rescue checkmark on a 32x32 grid.
 */
export function BrandMark({ className = "size-7" }: BrandMarkProps) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 32 32"
      fill="none"
      aria-hidden="true"
      className={`shrink-0 ${className}`}
    >
      <rect width="32" height="32" rx="7" fill="#0F6E6E" />
      <path
        d="M9 8.5H15.2C19.784 8.5 23.5 11.858 23.5 16C23.5 20.142 19.784 23.5 15.2 23.5H9V8.5Z"
        stroke="#FFFFFF"
        strokeWidth="2.5"
        strokeLinejoin="round"
      />
      <path
        d="M12.8 16.1L14.9 18.2L19 13.9"
        stroke="#FFFFFF"
        strokeWidth="2.4"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}
