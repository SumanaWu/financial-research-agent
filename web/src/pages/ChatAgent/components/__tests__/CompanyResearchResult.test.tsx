import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import CompanyResearchResult from '../CompanyResearchResult';
import { decideJudgments, dismissResearchAlert, getJudgmentTimeline, getResearchDelivery, getResearchUpdates, getResearchVersions, type ResearchDelivery } from '../../utils/api/companyResearch';

vi.mock('react-router', () => ({ useNavigate: () => vi.fn() }));
vi.mock('../../utils/api/companyResearch', () => ({ getResearchDelivery: vi.fn(), getResearchVersions: vi.fn(), getResearchUpdates: vi.fn(), decideJudgments: vi.fn(), dismissResearchAlert: vi.fn(), getJudgmentTimeline: vi.fn() }));
vi.mock('../../utils/api/files', () => ({ triggerFileDownload: vi.fn() }));
vi.mock('../../utils/api/threads', () => ({ createThreadWithTitle: vi.fn() }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

const delivery: ResearchDelivery = { state: 'partial', root: 'research/test', spec: { cik: '0000320193', as_of: '2024-12-31' } };

const renderCard = (props: { onLoadTurn?: () => void; onOpenFile?: (path: string) => void; onResume?: (message: string) => void; onMemo?: (message: string, format: 'docx' | 'pdf') => void } = {}) =>
  render(<QueryClientProvider client={new QueryClient()}><CompanyResearchResult threadId="test" workspaceId="ws" {...props} /></QueryClientProvider>);

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(getResearchVersions).mockResolvedValue([]);
  vi.mocked(getJudgmentTimeline).mockResolvedValue({ cik: '1', current: 'test', judgments: [] });
});

it('shows progress and completion even when the result is unchanged', async () => {
  let finish!: (value: ResearchDelivery) => void;
  vi.mocked(getResearchDelivery).mockResolvedValueOnce(delivery).mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  renderCard();
  fireEvent.click(await screen.findByRole('button', { name: 'companyResearch.refresh' }));
  expect(screen.getByRole('button', { name: 'companyResearch.checking' })).toBeDisabled();
  finish(delivery);
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('companyResearch.checked'));
});

it('reports a failed recheck while retaining the previous result', async () => {
  vi.mocked(getResearchDelivery).mockResolvedValueOnce(delivery).mockRejectedValueOnce(new Error('offline'));
  renderCard();
  fireEvent.click(await screen.findByRole('button', { name: 'companyResearch.refresh' }));
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('companyResearch.checkError'));
  expect(screen.getAllByText(/0000320193/).length).toBeGreaterThan(0);
});

it('opens the report in the side panel and shows step timings', async () => {
  const onOpenFile = vi.fn();
  vi.mocked(getResearchDelivery).mockResolvedValue({
    ...delivery,
    company: 'Apple Inc.',
    files: ['report.html', 'research.xlsx', 'metrics.json'],
    progress: { status: 'completed', steps: { collect: { status: 'done', duration_s: 12 }, prepare: { status: 'done', duration_s: 30 }, analysis: { status: 'done', duration_s: 95 }, finalize: { status: 'done', duration_s: 8 } } },
  });
  renderCard({ onOpenFile });
  fireEvent.click(await screen.findByRole('button', { name: /companyResearch.openReport/ }));
  expect(onOpenFile).toHaveBeenCalledWith('research/test/report.html');
  expect(screen.getByText('Apple Inc.')).toBeInTheDocument();
  expect(screen.getByText('30 s')).toBeInTheDocument();
  expect(screen.getByRole('tab', { name: 'companyResearch.tab.files' })).toBeInTheDocument();
  expect(screen.queryByRole('tab', { name: 'companyResearch.tab.judgments' })).toBeNull();
});

it('records a judgment decision and shows the confirmed state', async () => {
  vi.mocked(getResearchDelivery).mockResolvedValue({
    ...delivery,
    judgments: {
      items: [{ id: 'R1', kind: 'review', base_id: 'J1', statement: 'Fast growth.', verdict: 'weaken', reason: 'Slowed.', proposed_statement: 'Slower growth.', sources: ['a'] }],
      base_judgments: [{ id: 'J1', statement: 'Fast growth.', sources: [] }],
      decisions: {},
      confirmed: [],
    },
  });
  vi.mocked(decideJudgments).mockResolvedValue({ items: [], base_judgments: [], decisions: { R1: 'adopted' }, confirmed: [{ id: 'J1', statement: 'Slower growth.', sources: ['a'] }] });
  renderCard();
  fireEvent.click(await screen.findByRole('tab', { name: 'companyResearch.tab.judgments' }));
  expect(screen.getByText('companyResearch.verdict.weaken')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: /companyResearch.judgment.adopt$/ }));
  await waitFor(() => expect(decideJudgments).toHaveBeenCalledWith('test', { R1: 'adopted' }));
  await waitFor(() => expect(screen.getByRole('button', { name: /companyResearch.judgment.adopt$/ })).toHaveAttribute('aria-pressed', 'true'));
});

it('shows how each reviewed judgment fared across versions', async () => {
  vi.mocked(getResearchDelivery).mockResolvedValue({
    ...delivery,
    judgments: { items: [{ id: 'J9', kind: 'new', statement: 'New idea.', sources: [] }], base_judgments: [], decisions: {}, confirmed: [] },
  });
  vi.mocked(getJudgmentTimeline).mockResolvedValue({
    cik: '1', current: 'test',
    judgments: [
      { id: 'J1', statement: 'Slower growth.', counts: { weaken: 1 }, events: [
        { thread_id: 'a', as_of: '2024-09-28', version: 1, kind: 'proposed', decision: 'adopted', statement: 'Fast growth.' },
        { thread_id: 'test', as_of: '2024-12-28', version: 2, kind: 'review', decision: 'adopted', verdict: 'weaken', reason: 'Slowed.' },
      ] },
      { id: 'J9', statement: 'New idea.', counts: {}, events: [{ thread_id: 'test', as_of: '2024-12-28', version: 2, kind: 'proposed', decision: null }] },
    ],
    stats: { windows: [], judgments: 2, never_reviewed: 1, note: 'n',
      total: { support: 0, weaken: 1, mixed: 0, insufficient: 0, pending: 0, decided: 1, support_rate: 0 } },
  });
  renderCard();
  fireEvent.click(await screen.findByRole('tab', { name: 'companyResearch.tab.judgments' }));
  const history = await screen.findByRole('region', { name: 'companyResearch.judgment.history' });
  expect(await screen.findByTestId('judgment-backtest')).toHaveTextContent('companyResearch.judgment.backtest');
  expect(history).toHaveTextContent('Slower growth.');
  expect(history).toHaveTextContent('companyResearch.verdict.weaken');
  // A judgment never reviewed yet has no history line.
  expect(history).not.toHaveTextContent('New idea.');
});

it('checks for new filings and offers a review at the suggested cutoff', async () => {
  vi.mocked(getResearchDelivery).mockResolvedValue({ ...delivery, files: ['report.html'] });
  vi.mocked(getResearchUpdates).mockResolvedValue({
    cik: '0000320193', as_of: '2024-12-31', checked_at: 'now', suggested_as_of: '2025-01-31',
    filings: [{ accession: 'a', form: '10-Q', report_date: '2024-12-28', accepted: 'x', accepted_date: '2025-01-31' }],
  });
  renderCard();
  fireEvent.pointerDown(await screen.findByRole('button', { name: 'companyResearch.more' }), { button: 0, ctrlKey: false });
  fireEvent.click(await screen.findByRole('menuitem', { name: /companyResearch.updates.check/ }));
  expect(await screen.findByRole('button', { name: /companyResearch.updates.review/ })).toBeInTheDocument();
  expect(getResearchUpdates).toHaveBeenCalledWith('test');
});

it('shows the peer step for a peer comparison', async () => {
  vi.mocked(getResearchDelivery).mockResolvedValue({
    ...delivery, spec: { ...delivery.spec, peers: ['0000789019'] },
    progress: { status: 'running', steps: { collect: { status: 'done' }, peers: { status: 'running' } } },
  });
  renderCard();
  expect(await screen.findByText('companyResearch.step.peers')).toBeInTheDocument();
});

it('shows the peer table and the valuation figures of a delivered comparison', async () => {
  vi.mocked(getResearchDelivery).mockResolvedValue({
    ...delivery, company: 'Apple Inc.', files: ['report.html'],
    valuation: { price_date: '2024-12-31', market_cap: 3.78e12, pe: 40.38, ps: 9.68, fcf_yield: 0.0287 },
    peers: { companies: [
      { cik: '0000320193', name: 'Apple Inc.', primary: true, missing: false, period: '2024-09-28', values: { revenue: 3.9e11, net_margin: 0.24 }, pe: 40.4 },
      { cik: '0000789019', name: 'Microsoft', primary: false, missing: true, values: {} },
    ] },
  });
  renderCard();
  expect(await screen.findByTestId('research-valuation')).toHaveTextContent('40.4x');
  fireEvent.click(screen.getByRole('tab', { name: 'companyResearch.tab.peers' }));
  const table = screen.getByTestId('research-peer-table');
  expect(table).toHaveTextContent('Microsoft');
  expect(table).toHaveTextContent('companyResearch.peersTable.missing');
});

it('shows how the text was checked in the quality tab', async () => {
  vi.mocked(getResearchDelivery).mockResolvedValue({
    ...delivery,
    quality: {
      numbers: { checked: 40, matched: 40 },
      coverage_rate: 0.96,
      support_rate: 1,
      first_issues: 5,
      pending: ['trends', 'reviews2', 'J4'],
      revised: ['trends'],
      removed: [{ section: 'risks', text: 'A weak sentence', reason: 'not supported' }],
      dropped: [],
      judgment_conflicts: [],
      uncovered: {},
      unchecked: [],
    },
    run: {
      duration_s: 312.4, agents: 14, calls: 78, cost_usd: 0.206, cache_rate: 0.81,
      phases: [{ phase: 'analysis', seconds: 280, agents: 12, calls: 70, cost_usd: 0.19 }],
      slowest: [],
    },
  });
  renderCard();
  const pending = await screen.findByRole('button', { name: /companyResearch.partialReview/ });
  expect(pending).toHaveTextContent('companyResearch.quality.part.trends、companyResearch.quality.part.reviews 2、J4');
  fireEvent.click(pending);
  expect(screen.getByRole('tab', { name: 'companyResearch.tab.quality' })).toHaveAttribute('aria-selected', 'true');
  const panel = screen.getByTestId('research-quality');
  expect(panel).toHaveTextContent('40/40');
  expect(panel).toHaveTextContent('96%');
  expect(panel).toHaveTextContent('A weak sentence');
  // The run ledger sits beside the quality numbers.
  const ledger = screen.getByRole('region', { name: 'companyResearch.run.title' });
  expect(ledger).toHaveTextContent('analysis：280 s');
  expect(ledger).toHaveTextContent('$0.19');
});

it('continues a failed run from where it stopped, once per run', async () => {
  const onResume = vi.fn();
  vi.mocked(getResearchDelivery).mockResolvedValue({
    ...delivery,
    state: 'failed',
    progress: { status: 'failed', run_id: 'r1', current: 'analysis', steps: { collect: { status: 'done' }, prepare: { status: 'done' }, analysis: { status: 'failed' } } },
  });
  renderCard({ onResume });
  const button = await screen.findByRole('button', { name: /companyResearch.resume/ });
  expect(screen.getByText('companyResearch.failedResumeHint')).toBeInTheDocument();
  fireEvent.click(button);
  expect(onResume).toHaveBeenCalledWith('companyResearch.resumeMessage');
  expect(button).toBeDisabled();
});

it('asks for an investment memo from the menu and lists a written memo first under files', async () => {
  const onMemo = vi.fn();
  vi.mocked(getResearchDelivery).mockResolvedValue({ ...delivery, files: ['report.html'], memos: ['memo/memo.pdf'] });
  renderCard({ onMemo });
  fireEvent.pointerDown(await screen.findByRole('button', { name: 'companyResearch.more' }), { button: 0, ctrlKey: false });
  fireEvent.click(await screen.findByRole('menuitem', { name: /companyResearch.memo.pdf/ }));
  expect(onMemo).toHaveBeenCalledWith('companyResearch.memo.message', 'pdf');
  fireEvent.click(screen.getByRole('tab', { name: 'companyResearch.tab.files' }));
  const buttons = screen.getAllByRole('button').map(item => item.textContent).filter(text => text === 'memo/memo.pdf' || text === 'report.html');
  expect(buttons).toEqual(['memo/memo.pdf', 'report.html']);
});

it('shows the daily filing alert with the review and a dismiss', async () => {
  vi.mocked(dismissResearchAlert).mockResolvedValue();
  vi.mocked(getResearchDelivery).mockResolvedValue({
    ...delivery, files: ['report.html'],
    alerts: { filings: [{ accession: 'a', form: '10-Q', report_date: '2024-12-28', accepted: 'x', accepted_date: '2025-01-31' }], new: ['a'], suggested_as_of: '2025-01-31', checked_at: 'now' },
  });
  renderCard();
  const banner = await screen.findByTestId('research-updates');
  expect(banner).toHaveTextContent('companyResearch.updates.alert');
  expect(screen.getByRole('button', { name: /companyResearch.updates.review/ })).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'companyResearch.updates.dismiss' }));
  expect(dismissResearchAlert).toHaveBeenCalledWith('test');
  expect(screen.queryByTestId('research-updates')).toBeNull();
});

it('asks the server for a fresh deep check only on recheck', async () => {
  vi.mocked(getResearchDelivery).mockResolvedValue(delivery);
  renderCard();
  fireEvent.click(await screen.findByRole('button', { name: 'companyResearch.refresh' }));
  await waitFor(() => expect(getResearchDelivery).toHaveBeenCalledTimes(2));
  expect(vi.mocked(getResearchDelivery).mock.calls.map(c => c[1])).toEqual([false, true]);
});

it.each(['invalid', 'blocked'] as const)('hides files and adoption for %s research even with stale artifacts', async state => {
  vi.mocked(getResearchDelivery).mockResolvedValue({
    ...delivery, state, files: ['report.html', 'research.xlsx'],
    judgments: { items: [{ id: 'J1', kind: 'new', statement: 'Draft', sources: ['a'] }], base_judgments: [], decisions: {}, confirmed: [] },
  });
  renderCard({ onOpenFile: vi.fn() });
  await screen.findByTestId('research-state');
  expect(screen.queryByRole('button', { name: /companyResearch.openReport/ })).toBeNull();
  expect(screen.queryByRole('tab', { name: 'companyResearch.tab.files' })).toBeNull();
  expect(screen.queryByRole('tab', { name: 'companyResearch.tab.judgments' })).toBeNull();
});

it('shows the measures that fit the kind of company', async () => {
  vi.mocked(getResearchDelivery).mockResolvedValue({
    ...delivery, company: 'Apple Inc.', files: ['report.html'], industry: 'general',
    valuation: { price_date: '2024-12-31', market_cap: 3.78e12, pe: 40.38, ps: 9.68, fcf_yield: 0.0287 },
    fundamentals: { period: '2024-09-28', gross_margin: 0.462, operating_margin: 0.315, net_debt: 4.4e10, net_debt_basis: '长期债务 + 短期借款或商业票据 − 现金及等价物 + 短期投资' },
  });
  renderCard();
  const card = await screen.findByTestId('research-fundamentals');
  expect(card).toHaveTextContent('companyResearch.fundamentals.gross_margin');
  expect(card).toHaveTextContent('companyResearch.fundamentals.net_debt');
  expect(screen.getByTestId('research-valuation')).toHaveTextContent('companyResearch.valuation.fcfYield');
});

it('leaves free-cash-flow yield off a bank and shows its own measures', async () => {
  vi.mocked(getResearchDelivery).mockResolvedValue({
    ...delivery, company: 'JPMorgan', files: ['report.html'], industry: 'bank',
    valuation: { price_date: '2025-06-30', market_cap: 8e11, pe: 13.8, ps: 4.6, fcf_yield: -0.2 },
    fundamentals: { period: '2024-12-31', efficiency_ratio: 0.52, roe: 0.17, roa: 0.014 },
  });
  renderCard();
  const card = await screen.findByTestId('research-fundamentals');
  expect(card).toHaveTextContent('companyResearch.fundamentals.efficiency_ratio');
  expect(card).not.toHaveTextContent('companyResearch.fundamentals.gross_margin');
  expect(screen.getByTestId('research-valuation')).not.toHaveTextContent('companyResearch.valuation.fcfYield');
});

it('offers the way to the turn that started it only while that turn is not loaded', async () => {
  vi.mocked(getResearchDelivery).mockResolvedValue(delivery);
  const onLoadTurn = vi.fn();
  renderCard({ onLoadTurn });
  fireEvent.click(await screen.findByRole('button', { name: 'companyResearch.loadItsTurn' }));
  expect(onLoadTurn).toHaveBeenCalled();
});
