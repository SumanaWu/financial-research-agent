import { fireEvent, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithProviders } from '@/test/utils';
import WorkflowLauncher, { readParams } from '../WorkflowLauncher';
import WorkflowRunActions, { pendingQuestion } from '../WorkflowRunActions';
import { applyWorkflowLifecycle, createWorkflowRunState } from '../../session/subagents/workflowRunState';
import WorkflowSteps, { stepStatus } from '../WorkflowSteps';

const api = vi.hoisted(() => ({
  listWorkflows: vi.fn(), readWorkflow: vi.fn(), rehearseWorkflow: vi.fn(), deleteWorkflow: vi.fn(),
}));
vi.mock('../../utils/api/workflows', () => api);

const schema = {
  type: 'object', required: ['companies'],
  properties: { companies: { type: 'string', description: 'Which ones' }, years: { type: 'integer' }, format: { type: 'string', enum: ['docx', 'pdf'] } },
};
const entry = { name: 'compare', description: 'd', valid: true, source: 'saved', use_when: 'Two companies', params: schema, where: '', permissions: [] };

describe('readParams', () => {
  it('types each field and names the one that is missing or wrong', () => {
    expect(readParams(schema, { companies: 'A, B', years: '3' })).toEqual({ params: { companies: 'A, B', years: 3 } });
    expect(readParams(schema, {}).problem).toBe('companies');
    expect(readParams(schema, { companies: 'A', years: 'x' }).problem).toBe('years');
    expect(readParams({ properties: { items: { type: 'array' } } }, { items: 'a\nb\n' }).params).toEqual({ items: ['a', 'b'] });
  });
});

describe('WorkflowLauncher', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.listWorkflows.mockResolvedValue([entry, { ...entry, name: 'company-research', where: 'research', source: 'builtin' }]);
    api.rehearseWorkflow.mockResolvedValue({ ok: true, dispatches: 2, max_dispatches: 60, layers: 2, steps: ['1. Data (data-prep)'] });
  });

  it('makes a form from the params, rehearses, and starts with typed params', async () => {
    const onStart = vi.fn();
    renderWithProviders(<WorkflowLauncher onStart={onStart} />);
    fireEvent.click(screen.getByRole('button', { name: /workflows/i }));
    fireEvent.click(await screen.findByText('compare'));
    expect(screen.queryByText('company-research')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Start' }));
    expect(onStart).not.toHaveBeenCalled();
    expect(screen.getByRole('alert')).toHaveTextContent('companies');
    fireEvent.change(screen.getByLabelText(/companies/), { target: { value: 'KO, PEP' } });
    fireEvent.click(screen.getByRole('button', { name: /rehearse/i }));
    expect(await screen.findByTestId('workflow-rehearsal')).toHaveTextContent('2');
    fireEvent.click(screen.getByRole('button', { name: 'Start' }));
    expect(onStart).toHaveBeenCalledWith({ name: 'compare', params: { companies: 'KO, PEP' } });
  });

  it('asks once more before it deletes', async () => {
    api.deleteWorkflow.mockResolvedValue(undefined);
    renderWithProviders(<WorkflowLauncher onStart={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: /workflows/i }));
    fireEvent.click(await screen.findByText('compare'));
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    expect(api.deleteWorkflow).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm delete' }));
    await waitFor(() => expect(api.deleteWorkflow).toHaveBeenCalledWith('compare'));
  });
});

describe('WorkflowRunActions', () => {
  const run = (over: object) => ({ ...createWorkflowRunState({ name: 'team' }), ...over });

  it('answers the question a run stopped on', () => {
    const preview = JSON.stringify({ status: 'needs_input', key: 'basis', question: 'Which basis?', options: ['GAAP', 'Non-GAAP'] });
    expect(pendingQuestion('{"status":"done"}')).toBeNull();
    const onStart = vi.fn();
    renderWithProviders(<WorkflowRunActions run={run({ status: 'completed', resultPreview: preview })} taskId="abc" onStart={onStart} />);
    fireEvent.click(screen.getByRole('button', { name: 'GAAP' }));
    expect(onStart).toHaveBeenCalledWith({ resume_from: 'abc', answers: { basis: 'GAAP' } });
  });

  it('sends a requirement while running, continues a stopped run, keeps a finished one', async () => {
    const onSteer = vi.fn().mockResolvedValue({});
    const view = renderWithProviders(<WorkflowRunActions run={run({})} taskId="abc" onSteer={onSteer} />);
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'add Target' } });
    fireEvent.click(screen.getByRole('button'));
    expect(onSteer).toHaveBeenCalledWith('add Target');
    expect(await screen.findByRole('status')).toBeInTheDocument();
    view.unmount();
    const onStart = vi.fn();
    const failed = renderWithProviders(<WorkflowRunActions run={run({ status: 'failed' })} taskId="abc" onStart={onStart} />);
    fireEvent.click(screen.getByRole('button'));
    expect(onStart).toHaveBeenCalledWith({ resume_from: 'abc' });
    failed.unmount();
    const onSave = vi.fn();
    renderWithProviders(<WorkflowRunActions run={run({ status: 'completed' })} taskId="abc" onSave={onSave} />);
    fireEvent.click(screen.getByRole('button'));
    expect(onSave.mock.calls[0][0]).toContain('abc');
  });
});

describe('WorkflowSteps', () => {
  it('reads the plan frames and says where each step stands', () => {
    let run = applyWorkflowLifecycle(undefined, { phase: 'run_started', name: 'team', max_agents: 60 });
    run = applyWorkflowLifecycle(run, { phase: 'plan', steps: [
      { id: 'a', title: 'Data', by: 'data-prep', needs: [] },
      { id: 'b', title: 'Compare', by: 'equity-analyst', needs: ['a'] },
      { id: 'c', title: 'File', by: 'action:render_claims', needs: ['b'] },
    ] });
    run = applyWorkflowLifecycle(run, { phase: 'child_started', seq: 0, label: 'Data', subagent_type: 'data-prep', workflow_phase: 'Data' });
    run = applyWorkflowLifecycle(run, { phase: 'child_done', seq: 0, status: 'ok', workflow_phase: 'Data' });
    run = applyWorkflowLifecycle(run, { phase: 'child_started', seq: 1, label: 'Compare', subagent_type: 'equity-analyst', workflow_phase: 'Compare' });
    expect(run.maxAgents).toBe(60);
    expect(run.steps.map((step) => stepStatus(step, run))).toEqual(['done', 'running', 'waiting']);
    // A plan made again adds to the first.
    const again = applyWorkflowLifecycle(run, { phase: 'plan', steps: [{ id: 'd', by: 'research', needs: ['a'] }] });
    expect(again.steps.map((step) => step.id)).toEqual(['a', 'b', 'c', 'd']);
    renderWithProviders(<WorkflowSteps run={run} />);
    expect(screen.getByTestId('workflow-steps')).toHaveTextContent('after Data');
  });
});
