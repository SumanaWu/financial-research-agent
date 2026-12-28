import type { SimCurveDay, SimDecision } from './api';

/** How a decision is drawn: filled for more risk, hollow for less, a small dot for none. */
export type MarkShape = 'in' | 'out' | 'still';

const SHAPE = { buy: 'in', add: 'in', trim: 'out', sell: 'out', hold: 'still', avoid: 'still' } as const;

export function shapeOf(action: SimDecision['action']): MarkShape {
  return SHAPE[action];
}

/** A decision waiting for its review once the day it named has come. */
export function isDue(d: SimDecision, today: string): boolean {
  return !d.reviewed_at && d.review_on <= today;
}

/** The calendar day in New York, where the sessions are. */
const newYork = new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit' });
export function newYorkDay(at: string | number): string {
  return newYork.format(new Date(at));
}

export interface Mark {
  decision: SimDecision;
  day: string;
  value: number;
  /** Its place among those of the same day, so they stack rather than cover each other. */
  nth: number;
}

/** Each decision on the curve: at the close of its day, or the last one before it. */
export function marksOf(days: readonly SimCurveDay[], decisions: readonly SimDecision[]): Mark[] {
  if (!days.length) return [];
  const taken = new Map<string, number>();
  return [...decisions].sort((a, b) => a.made_at.localeCompare(b.made_at)).map((decision) => {
    const made = newYorkDay(decision.made_at);
    const at = days.findLast((d) => d.day <= made) ?? days[0];
    const nth = taken.get(at.day) ?? 0;
    taken.set(at.day, nth + 1);
    return { decision, day: at.day, value: at.equity, nth };
  });
}
