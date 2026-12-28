import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import * as api from '../utils/api';
import SimAccount from '../SimAccount';

vi.mock('../utils/api');
// The canvas is checked in a browser; what is asked of it is not the page's text.
vi.mock('../components/EquityChart', () => ({ EquityChart: () => null }));

const account: api.SimAccountState = {
  opened_on: '2026-12-01', opening_cash: 100_000, benchmark: 'SPY', as_of: '2026-12-24T18:00:00Z', day: '2026-12-24', equity: 103_482.15, cash: 60_000, day_change: 412.3, day_change_pct: 0.004,
  total_return: 0.0348, benchmark_return: 0.021, dividends: 0, fees: 0, prices_late: null,
  holdings: [{ symbol: 'KO', quantity: 100, average_cost: 90, price: 94, as_of: null, venue: null, value: 9400, weight: 0.0908, gain: 400, gain_pct: 0.0444, day_pct: null, sector: 'Staples' }],
  open_orders: [{ order_id: 'o1', symbol: 'MSFT', side: 'buy', quantity: 5, type: 'market', limit_price: null, status: 'working', placed_at: '2026-12-24T15:00:00Z' }],
  room: {
    largest_position: { used: 0.0908, limit: 0.1 }, largest_sector: { used: 0.0908, limit: 0.3, name: 'Staples' }, cash: { used: 0.58, limit: 0.05 },
    orders_today: { used: 1, limit: 5 }, below_high: { used: 0, limit: 0.15 },
  },
  decisions_due: [], notices: [], settings: { max_position: 0.1, max_sector: 0.3, min_cash: 0.05, max_orders_a_day: 5, max_drawdown: 0.15, auto_approve: true, auto_run: false, daily_cny: 50 },
  spend: { limit_cny: 50, spent_cny: 3.2, rate: 6.7, day: '2026-12-24' },
};
const decision: api.SimDecision = {
  decision_id: 'd1', symbol: 'KO', action: 'buy', reason: 'steady cash flow', objection: 'slow growth', wrong_if: 'volumes fall twice', review_on: '2099-01-01', made_at: '2026-12-02T15:00:00Z',
  price: 90, order_id: null, order_status: null, filled_price: 90, filled_quantity: 100, thread_id: 't1', review: null, reviewed_at: null, since: { return: 0.04, benchmark: 0.02, excess: 0.02 },
};

function page() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter><SimAccount /></MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.mocked(api.getSimAccount).mockResolvedValue({ account, available: true });
  vi.mocked(api.getSimCurve).mockResolvedValue({ days: [], decisions: [decision] });
  localStorage.clear();
});

describe('the simulated account page', () => {
  it('names the session its day change belongs to once that day is over', async () => {
    page();
    expect(await screen.findByRole('columnheader', { name: 'Dec 24' })).toBeInTheDocument();
  });

  it('invites to open one, and sends the amount that was typed', async () => {
    vi.mocked(api.getSimAccount).mockResolvedValue({ account: null, available: true });
    vi.mocked(api.openSimAccount).mockResolvedValue({ account, available: true });
    page();
    const cash = await screen.findByLabelText('Opening cash (USD)');
    fireEvent.change(cash, { target: { value: '500' } });
    expect(screen.getByRole('button', { name: 'Open the account' })).toBeDisabled();
    fireEvent.change(cash, { target: { value: '50,000' } });
    fireEvent.click(screen.getByRole('button', { name: 'Open the account' }));
    await waitFor(() => expect(api.openSimAccount).toHaveBeenCalledWith(50_000));
  });

  it('says what is missing when the server has no price feed', async () => {
    vi.mocked(api.getSimAccount).mockResolvedValue({ account: null, available: false });
    page();
    expect(await screen.findByText(/ALPACA_API_KEY_ID/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Open the account' })).toBeNull();
  });

  it('opens a decision on its reasons and the case against it', async () => {
    page();
    const row = await screen.findByRole('button', { name: /steady cash flow/ });
    expect(screen.queryByText('slow growth')).toBeNull();
    fireEvent.click(row);
    expect(screen.getByText('slow growth')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open the chat it was made in' })).toHaveAttribute('href', '/chat/t/t1');
  });

  it('hides amounts with the switch every page shares, and keeps the percents', async () => {
    page();
    expect(await screen.findByText('$103,482.15')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /hide/i }));
    expect(screen.queryByText('$103,482.15')).toBeNull();
    expect(screen.getByText('+3.48%')).toBeInTheDocument();
  });

  it('sends only what was changed, a percent as a share', async () => {
    vi.mocked(api.changeSimAccount).mockResolvedValue({ account, available: true });
    page();
    fireEvent.click(await screen.findByRole('button', { name: 'Settings' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.change(within(dialog).getByLabelText('One stock, at most'), { target: { value: '8' } });
    fireEvent.click(within(dialog).getByRole('switch', { name: 'Run on its own' }));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(api.changeSimAccount).toHaveBeenCalledWith({ auto_run: true, max_position: 0.08 }));
  });
});
