interface RateHeadlineProps {
  /** 0 to 100, or null while there is nothing to measure. */
  percent: number | null;
  children: string;
}

/** The one number a page is judged on, with its share drawn underneath. */
export function RateHeadline({ percent, children }: RateHeadlineProps) {
  return (
    <div>
      <p className="flex items-baseline gap-2.5 tabular-nums">
        <span className="wide text-4xl leading-none font-semibold text-accent">
          {percent === null ? "—" : `${percent.toFixed(1)}%`}
        </span>
        <span className="text-[15px] text-ink">{children}</span>
      </p>
      <div aria-hidden="true" className="mt-2 h-1.5 overflow-hidden rounded-full bg-rule">
        <div
          className="h-full rounded-full bg-accent"
          style={{ width: `${Math.min(percent ?? 0, 100)}%` }}
        />
      </div>
    </div>
  );
}
