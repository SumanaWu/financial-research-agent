// @vitest-environment node
import { describe, expect, it } from 'vitest';
import type { SimDecision } from '../utils/api';
import { isDue, marksOf, newYorkDay } from '../utils/markers';

const decision = (id: string, made_at: string, more: Partial<SimDecision> = {}): SimDecision => ({
  decision_id: id, symbol: 'KO', action: 'buy', reason: 'r', objection: 'o', wrong_if: 'w', review_on: '2027-01-05', made_at, price: 1, order_id: null,
  order_status: null, filled_price: null, filled_quantity: null, thread_id: null, review: null, reviewed_at: null, ...more,
});
const day = (d: string, equity: number) => ({ day: d, equity, benchmark: 100 });
const days = [day('2026-12-23', 100), day('2026-12-24', 101), day('2026-12-28', 102)];

describe('where a decision sits on the curve', () => {
  it('sits on its own day, or the last session before a weekend', () => {
    const marks = marksOf(days, [decision('sat', '2026-12-26T15:00:00Z'), decision('thu', '2026-12-24T15:00:00Z')]);
    expect(marks.map((m) => [m.decision.decision_id, m.day, m.nth])).toEqual([['thu', '2026-12-24', 0], ['sat', '2026-12-24', 1]]);
    expect(marks[0].value).toBe(101);
  });

  it('counts days in New York, not where the reader is', () => {
    expect(newYorkDay('2026-12-24T03:00:00Z')).toBe('2026-12-23');
  });

  it('has nowhere to put one before there is a curve', () => {
    expect(marksOf([], [decision('a', '2026-12-24T15:00:00Z')])).toEqual([]);
  });

  it('is due from the day it named until it is reviewed', () => {
    const d = decision('a', '2026-12-24T15:00:00Z');
    expect([isDue(d, '2027-01-04'), isDue(d, '2027-01-05'), isDue({ ...d, reviewed_at: '2027-01-05T10:00:00Z' }, '2027-01-06')]).toEqual([false, true, false]);
  });
});
