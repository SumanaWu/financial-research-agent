import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import CompanyResearchResult from '../CompanyResearchResult';
import { decideJudgments, getResearchDelivery, getResearchVersions, type ResearchDelivery } from '../../utils/api/companyResearch';

vi.mock('react-router', () => ({ useNavigate: () => vi.fn() }));
vi.mock('../../utils/api/companyResearch', () => ({ getResearchDelivery: vi.fn(), getResearchVersions: vi.fn(), decideJudgments: vi.fn() }));
vi.mock('../../utils/api/files', () => ({ triggerFileDownload: vi.fn() }));
vi.mock('../../utils/api/threads', () => ({ createThreadWithTitle: vi.fn() }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

const delivery: ResearchDelivery = { state: 'partial', root: 'research/test', spec: { cik: '0000320193', as_of: '2024-12-31' } };

const renderCard = (props: { onOpenFile?: (path: string) => void } = {}) =>
  render(<QueryClientProvider client={new QueryClient()}><CompanyResearchResult threadId="test" workspaceId="ws" {...props} /></QueryClientProvider>);

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(getResearchVersions).mockResolvedValue([]);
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
