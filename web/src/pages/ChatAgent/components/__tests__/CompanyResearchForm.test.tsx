import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { vi, test, expect } from 'vitest';
import CompanyResearchForm from '../CompanyResearchForm';
const { navigate, resolve, create } = vi.hoisted(() => ({ navigate: vi.fn(), resolve: vi.fn(), create: vi.fn() }));
vi.mock('react-router', () => ({ useNavigate: () => navigate }));
vi.mock('../../utils/api/companyResearch', () => ({ resolveResearchCompany: resolve }));
vi.mock('../../utils/api/threads', () => ({ createThreadWithTitle: create }));
test('confirms identity before creating a research thread and sending its opening scope', async () => {
  resolve.mockResolvedValue([{ cik: '0000320193', name: 'Apple', ticker: 'AAPL' }]);
  create.mockResolvedValue({ thread_id: 'new-thread' });
  render(<CompanyResearchForm workspaceId="workspace" />);
  fireEvent.click(screen.getByRole('button', { name: /公司研究|Company research/ }));
  fireEvent.change(screen.getByLabelText(/SEC/), { target: { value: "Test contact@domain.org" } });
  fireEvent.change(screen.getByLabelText(/Ticker|ticker/), { target: { value: "AAPL" } });
  fireEvent.submit(screen.getByRole('button', { name: /查找公司|Find company/ }).closest('form')!);
  await screen.findByText(/Apple/);
  expect(create).not.toHaveBeenCalled();
  fireEvent.submit(screen.getByRole('button', { name: /开始研究|Start research/ }).closest('form')!);
  await waitFor(() => expect(navigate).toHaveBeenCalled());
  expect(create.mock.calls[0][0].companyResearch.cik).toBe('0000320193');
});

function fillIdentity() {
  const field = screen.queryByLabelText(/SEC/);
  if (field) fireEvent.change(field, { target: { value: 'Test contact@domain.org' } });
}

test('the default range is spelled out and sends no start date', async () => {
  resolve.mockResolvedValue([{ cik: '0000320193', name: 'Apple', ticker: 'AAPL' }]);
  create.mockReset(); create.mockResolvedValue({ thread_id: 'new-thread' });
  render(<CompanyResearchForm workspaceId="workspace" />);
  fireEvent.click(screen.getByRole('button', { name: /公司研究|Company research/ }));
  const hint = screen.getByTestId('research-range-hint');
  expect(hint.textContent).toMatch(/2 年|two years/);
  expect(hint.textContent).toMatch(/8/);
  expect(screen.getByRole('radio', { name: /默认|Default/ })).toHaveAttribute('aria-checked', 'true');
  fillIdentity();
  fireEvent.change(screen.getByLabelText(/Ticker|ticker/), { target: { value: 'AAPL' } });
  fireEvent.submit(screen.getByRole('button', { name: /查找公司|Find company/ }).closest('form')!);
  await screen.findByText(/Apple/);
  fireEvent.submit(screen.getByRole('button', { name: /开始研究|Start research/ }).closest('form')!);
  await waitFor(() => expect(create).toHaveBeenCalled());
  expect(create.mock.calls[0][0].companyResearch.start).toBeUndefined();
});

test('a preset fills the start date and follows the as-of date', async () => {
  resolve.mockResolvedValue([{ cik: '0000320193', name: 'Apple', ticker: 'AAPL' }]);
  create.mockReset(); create.mockResolvedValue({ thread_id: 'new-thread' });
  render(<CompanyResearchForm workspaceId="workspace" />);
  fireEvent.click(screen.getByRole('button', { name: /公司研究|Company research/ }));
  fireEvent.change(screen.getByLabelText(/截止日|Research cutoff/), { target: { value: '2024-12-31' } });
  fireEvent.click(screen.getByRole('radio', { name: /近 3 年|3 years/ }));
  const start = screen.getByLabelText(/开始日期|Start date/) as HTMLInputElement;
  expect(start.value).toBe('2021-12-31');
  fireEvent.change(screen.getByLabelText(/截止日|Research cutoff/), { target: { value: '2024-06-30' } });
  expect((screen.getByLabelText(/开始日期|Start date/) as HTMLInputElement).value).toBe('2021-06-30');
  fillIdentity();
  fireEvent.change(screen.getByLabelText(/Ticker|ticker/), { target: { value: 'AAPL' } });
  fireEvent.submit(screen.getByRole('button', { name: /查找公司|Find company/ }).closest('form')!);
  await screen.findByText(/Apple/);
  fireEvent.submit(screen.getByRole('button', { name: /开始研究|Start research/ }).closest('form')!);
  await waitFor(() => expect(create).toHaveBeenCalled());
  expect(create.mock.calls[0][0].companyResearch.start).toBe('2021-06-30');
  expect(create.mock.calls[0][0].title).toMatch(/2021-06-30/);
});

test('a range shorter than a year is refused before anything is created', async () => {
  resolve.mockResolvedValue([{ cik: '0000320193', name: 'Apple', ticker: 'AAPL' }]);
  create.mockReset();
  render(<CompanyResearchForm workspaceId="workspace" />);
  fireEvent.click(screen.getByRole('button', { name: /公司研究|Company research/ }));
  fireEvent.change(screen.getByLabelText(/截止日|Research cutoff/), { target: { value: '2024-12-31' } });
  fireEvent.click(screen.getByRole('radio', { name: /自定义|Custom/ }));
  fireEvent.change(screen.getByLabelText(/开始日期|Start date/), { target: { value: '2024-06-30' } });
  expect(screen.getByText(/至少 1 年|at least one year/)).toBeInTheDocument();
  fillIdentity();
  fireEvent.change(screen.getByLabelText(/Ticker|ticker/), { target: { value: 'AAPL' } });
  fireEvent.submit(screen.getByRole('button', { name: /查找公司|Find company/ }).closest('form')!);
  await screen.findByText(/Apple/);
  fireEvent.submit(screen.getByRole('button', { name: /开始研究|Start research/ }).closest('form')!);
  await waitFor(() => expect(screen.getAllByText(/至少 1 年|at least one year/).length).toBeGreaterThan(0));
  expect(create).not.toHaveBeenCalled();
});

test('peers are resolved with the company and sent in the scope', async () => {
  resolve.mockReset();
  resolve.mockImplementation(async (symbol: string) => ({
    AAPL: [{ cik: '0000320193', name: 'Apple', ticker: 'AAPL' }],
    MSFT: [{ cik: '0000789019', name: 'Microsoft', ticker: 'MSFT' }],
    GOOGL: [{ cik: '0001652044', name: 'Alphabet', ticker: 'GOOGL' }],
  } as Record<string, unknown[]>)[symbol] ?? []);
  create.mockReset(); create.mockResolvedValue({ thread_id: 'new-thread' });
  render(<CompanyResearchForm workspaceId="workspace" />);
  fireEvent.click(screen.getByRole('button', { name: /公司研究|Company research/ }));
  fillIdentity();
  fireEvent.change(screen.getByLabelText(/Ticker|ticker/), { target: { value: 'AAPL' } });
  fireEvent.change(screen.getByLabelText(/同业比较|Compare with peers/), { target: { value: 'msft, googl AAPL' } });
  fireEvent.submit(screen.getByRole('button', { name: /查找公司|Find company/ }).closest('form')!);
  await screen.findByTestId('research-peers');
  fireEvent.submit(screen.getByRole('button', { name: /开始研究|Start research/ }).closest('form')!);
  await waitFor(() => expect(create).toHaveBeenCalled());
  expect(create.mock.calls[0][0].companyResearch.peers).toEqual(['0000789019', '0001652044']);
  expect(create.mock.calls[0][0].title).toMatch(/AAPL vs MSFT, GOOGL/);
});

test('an unknown peer is named before anything starts', async () => {
  resolve.mockReset();
  resolve.mockImplementation(async (symbol: string) => (symbol === 'AAPL' ? [{ cik: '0000320193', name: 'Apple', ticker: 'AAPL' }] : []));
  create.mockReset();
  render(<CompanyResearchForm workspaceId="workspace" />);
  fireEvent.click(screen.getByRole('button', { name: /公司研究|Company research/ }));
  fillIdentity();
  fireEvent.change(screen.getByLabelText(/Ticker|ticker/), { target: { value: 'AAPL' } });
  fireEvent.change(screen.getByLabelText(/同业比较|Compare with peers/), { target: { value: 'ZZZZ' } });
  fireEvent.submit(screen.getByRole('button', { name: /查找公司|Find company/ }).closest('form')!);
  expect(await screen.findByText(/ZZZZ/)).toBeInTheDocument();
  expect(screen.queryByTestId('research-candidate')).toBeNull();
});

test('a review starts from the base research focus', async () => {
  const { Dialog } = await import('@/components/ui/dialog');
  const { CompanyResearchDialog } = await import('../CompanyResearchForm');
  render(
    <Dialog open>
      <CompanyResearchDialog workspaceId="workspace" onOpenChange={() => {}} base={{ threadId: 't1', company: { cik: '0000320193', name: 'Apple', ticker: 'AAPL' }, asOf: '2024-12-31', focus: '服务能否弥补 iPhone' }} />
    </Dialog>,
  );
  expect(screen.getByDisplayValue('服务能否弥补 iPhone')).toBeInTheDocument();
});

test('a foreign filer is refused at the form', async () => {
  resolve.mockReset(); resolve.mockResolvedValue([{ cik: '0001046179', name: 'Taiwan Semiconductor', ticker: 'TSM', filer: 'foreign' }]);
  create.mockReset();
  render(<CompanyResearchForm workspaceId="workspace" />);
  fireEvent.click(screen.getByRole('button', { name: /公司研究|Company research/ }));
  fillIdentity();
  fireEvent.change(screen.getByLabelText(/Ticker|ticker/), { target: { value: 'TSM' } });
  fireEvent.submit(screen.getByRole('button', { name: /查找公司|Find company/ }).closest('form')!);
  expect(await screen.findByText(/20-F/)).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /开始研究|Start research/ })).toBeNull();
  expect(create).not.toHaveBeenCalled();
});
