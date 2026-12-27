import { describe, expect, it, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { TeamItem } from '../../utils/api/team';
import { TeamDock, TeamTimelineList } from '../TeamTimeline';

const api = vi.hoisted(() => ({ getTeamTimeline: vi.fn(), answerTeamQuestion: vi.fn() }));
vi.mock('../../utils/api/team', () => api);

const THREAD = '11111111-1111-4111-8111-111111111111';
const asked: TeamItem = {
  id: 'b1', kind: 'question', text: '大中华区营收？', at: 1000, answered_at: 1040, status: 'answered', answer: '75.45 亿美元',
  from: { kind: 'task', task_id: 'w1', role: 'research' }, to: { kind: 'task', task_id: 'd1', role: 'data-prep' },
};
const forYou: TeamItem = {
  id: 'b2', kind: 'question', text: '用哪个利润率？', at: 1050, status: 'open', assume: '营业利润率', for_user: true, asker_running: true,
  from: { kind: 'task', task_id: 'w1', role: 'research' }, to: { kind: 'user' },
};
const fell: TeamItem = {
  id: 'b3', kind: 'correction', text: '营收 889.0 亿美元', at: 1060, other: { id: 'b4', text: '营收 913.6 亿美元', sources: [] },
  told: [{ kind: 'task', task_id: 'w1', role: 'research' }],
};

const dock = (props: Partial<Parameters<typeof TeamDock>[0]> = {}) =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <TeamDock threadId={THREAD} working active onLate={vi.fn()} {...props} />
    </QueryClientProvider>,
  );

describe('TeamTimeline', () => {
  beforeEach(() => { api.getTeamTimeline.mockReset(); api.answerTeamQuestion.mockReset(); });

  it('names who asked whom, what came back and what fell, and opens a member', () => {
    const open = vi.fn();
    render(<TeamTimelineList items={[asked, fell]} onOpen={open} />);
    expect(screen.getByText('75.45 亿美元')).toBeInTheDocument();
    expect(screen.getByText('营收 889.0 亿美元')).toHaveClass('line-through');
    fireEvent.click(screen.getByRole('button', { name: /data-prep/ }));
    expect(open).toHaveBeenCalledWith('d1');
  });

  it('puts a question to the reader in front and sends the answer', async () => {
    api.getTeamTimeline.mockResolvedValue({ items: [asked, forYou], waiting_for_user: 1 });
    api.answerTeamQuestion.mockResolvedValue({ state: 'delivered' });
    const onLate = vi.fn();
    dock({ onLate });
    fireEvent.change(await screen.findByLabelText(/用哪个利润率/), { target: { value: '毛利率' } });
    fireEvent.submit(screen.getByLabelText(/用哪个利润率/).closest('form')!);
    await waitFor(() => expect(api.answerTeamQuestion).toHaveBeenCalledWith(THREAD, 'b2', '毛利率'));
    expect(onLate).not.toHaveBeenCalled();
  });

  it('hands an answer that came too late to the main agent', async () => {
    api.getTeamTimeline.mockResolvedValue({ items: [{ ...forYou, asker_running: false }], waiting_for_user: 1 });
    api.answerTeamQuestion.mockResolvedValue({ state: 'late', question: forYou.text, assume: forYou.assume });
    const onLate = vi.fn();
    dock({ onLate, working: false });
    fireEvent.change(await screen.findByLabelText(/用哪个利润率/), { target: { value: '毛利率' } });
    fireEvent.submit(screen.getByLabelText(/用哪个利润率/).closest('form')!);
    await waitFor(() => expect(onLate).toHaveBeenCalledWith(expect.stringContaining('毛利率')));
  });

  it('shows nothing at rest without a question for the reader', async () => {
    api.getTeamTimeline.mockResolvedValue({ items: [asked], waiting_for_user: 0 });
    const { container } = dock({ working: false });
    await waitFor(() => expect(api.getTeamTimeline).toHaveBeenCalled());
    expect(container.querySelector('section')).toBeNull();
  });
});
