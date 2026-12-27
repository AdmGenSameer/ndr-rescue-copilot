const IST_OFFSET_MS = 5.5 * 60 * 60 * 1000;
const DAY_MS = 24 * 60 * 60 * 1000;

export interface ReattemptDate {
  /** Days from today in IST. */
  offset: number;
  /** 0 is Sunday, as in Date.getUTCDay(). */
  weekday: number;
  value: string;
  label: string;
}

/** Today to +3 days in IST, without Sundays: the only dates the TMS accepts. */
export function istReattemptDates(): ReattemptDate[] {
  const istNow = Date.now() + IST_OFFSET_MS;
  return [0, 1, 2, 3]
    .map((offset) => ({ offset, day: new Date(istNow + offset * DAY_MS) }))
    .filter(({ day }) => day.getUTCDay() !== 0)
    .map(({ offset, day }) => {
      const label = day.toLocaleDateString("en-IN", {
        weekday: "short",
        day: "numeric",
        month: "short",
        timeZone: "UTC",
      });
      return {
        offset,
        weekday: day.getUTCDay(),
        value: day.toISOString().slice(0, 10),
        label: offset === 0 ? `Today, ${label}` : label,
      };
    });
}
