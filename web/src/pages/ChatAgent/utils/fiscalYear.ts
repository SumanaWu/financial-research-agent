// Named as the report names it (core.fiscal_year): read a week early, so a
// 52/53-week year closing on January 2 is the year before.
export function fiscalYear(end: string): string {
  const day = new Date(`${end}T00:00:00Z`);
  day.setUTCDate(day.getUTCDate() - 7);
  return String(day.getUTCFullYear());
}
