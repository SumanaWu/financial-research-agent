import { api } from '@/api/client';
import type { OrderStatus } from '@/types/orders';

/** The simulated stock account: `/api/v1/sim-account`. Fractions are of one. */

export interface SimHolding {
  symbol: string;
  quantity: number;
  average_cost: number;
  price: number;
  as_of: string | null;
  venue: string | null;
  value: number;
  weight: number;
  gain: number;
  gain_pct: number;
  day_pct: number | null;
  sector: string | null;
}

export interface SimOrder {
  order_id: string;
  symbol: string;
  side: 'buy' | 'sell';
  quantity: number;
  type: 'market' | 'limit';
  limit_price: number | null;
  status: OrderStatus;
  placed_at: string;
}

export type SimAction = 'buy' | 'add' | 'hold' | 'trim' | 'sell' | 'avoid';

export interface SimReview {
  verdict: 'right' | 'wrong' | 'unclear';
  because: 'judgment' | 'luck' | 'both';
  lesson: string;
}

export interface SimDecision {
  decision_id: string;
  symbol: string;
  action: SimAction;
  reason: string;
  objection: string;
  wrong_if: string;
  review_on: string;
  made_at: string;
  price: number | null;
  order_id: string | null;
  order_status: OrderStatus | null;
  filled_price: number | null;
  filled_quantity: number | null;
  thread_id: string | null;
  review: SimReview | null;
  reviewed_at: string | null;
  /** What the stock and the benchmark did since, up to the review. On the curve's decisions only. */
  since?: { return: number | null; benchmark: number | null; excess: number | null };
}

interface Room {
  used: number;
  limit: number;
}

export interface SimLimits {
  max_position: number;
  max_sector: number;
  min_cash: number;
  max_orders_a_day: number;
  max_drawdown: number;
}

export interface SimSettings extends SimLimits {
  auto_approve: boolean;
  auto_run: boolean;
  daily_cny: number;
}

export interface SimAccountState {
  opened_on: string;
  opening_cash: number;
  benchmark: string;
  as_of: string;
  /** The session the value and the day's change are of. */
  day: string;
  equity: number;
  cash: number;
  day_change: number;
  day_change_pct: number;
  total_return: number;
  benchmark_return: number;
  dividends: number;
  fees: number;
  /** Why live prices are missing, when the last closes stand in for them. */
  prices_late: string | null;
  holdings: SimHolding[];
  open_orders: SimOrder[];
  room: {
    largest_position: Room;
    largest_sector: Room & { name: string | null };
    cash: Room;
    orders_today: Room;
    below_high: Room;
  };
  decisions_due: SimDecision[];
  notices: { symbol: string | null; kind: string; day: string | null }[];
  settings: SimSettings;
  spend: { limit_cny: number; spent_cny: number; rate: number; day: string };
}

export interface SimAccountAnswer {
  account: SimAccountState | null;
  /** Whether the server has the price feed the account needs. */
  available: boolean;
}

export interface SimCurveDay {
  day: string;
  equity: number;
  benchmark: number;
}

export interface SimCurve {
  days: SimCurveDay[];
  decisions: SimDecision[];
}

const BASE = '/api/v1/sim-account';

export async function getSimAccountStatus(): Promise<{ open: boolean; available: boolean }> {
  return (await api.get<{ open: boolean; available: boolean }>(`${BASE}/status`)).data;
}

export async function getSimAccount(): Promise<SimAccountAnswer> {
  return (await api.get<SimAccountAnswer>(BASE)).data;
}

export async function getSimCurve(): Promise<SimCurve> {
  return (await api.get<SimCurve>(`${BASE}/curve`)).data;
}

export async function openSimAccount(cash: number): Promise<SimAccountAnswer> {
  return (await api.post<SimAccountAnswer>(BASE, { cash })).data;
}

export async function changeSimAccount(settings: Partial<SimSettings>): Promise<SimAccountAnswer> {
  return (await api.patch<SimAccountAnswer>(BASE, settings)).data;
}

export async function closeSimAccount(): Promise<void> {
  await api.delete(BASE);
}

export async function cancelSimOrder(orderId: string): Promise<void> {
  await api.post(`${BASE}/orders/${encodeURIComponent(orderId)}/cancel`);
}

export type SimExport = 'ledger' | 'decisions' | 'spend';

export async function exportSimAccount(what: SimExport): Promise<string> {
  return (await api.get<string>(`${BASE}/export/${what}.csv`, { responseType: 'text' })).data;
}
