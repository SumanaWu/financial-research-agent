import { useTranslation } from 'react-i18next';
import type { WorkflowRunState, WorkflowStep } from '../session/subagents/workflowRunState';

export type StepStatus = 'waiting' | 'running' | 'done' | 'failed';

/** Where a step stands, from the agents that ran under its title. A step no
 *  agent runs (a program's) counts as done once one after it has started. */
export function stepStatus(step: WorkflowStep, run: WorkflowRunState): StepStatus {
  const own = run.children.filter((child) => child.phase === step.title);
  if (own.some((child) => child.status === 'running')) return 'running';
  if (own.length > 0) return own[own.length - 1].status === 'ok' ? 'done' : 'failed';
  if (run.status === 'completed' || run.steps.some((next) => next.needs.includes(step.id) && stepStatus(next, run) !== 'waiting')) return 'done';
  return 'waiting';
}

const DOT: Record<StepStatus, string> = {
  waiting: 'bg-(--color-border-default)',
  running: 'bg-(--color-accent-primary)',
  done: 'bg-(--color-success)',
  failed: 'bg-(--color-loss)',
};

/** The run's steps in the order they can start, each with what it waits for. */
export default function WorkflowSteps({ run }: { run: WorkflowRunState }) {
  const { t } = useTranslation();
  if (run.steps.length < 2) return null;
  const titles = new Map(run.steps.map((step) => [step.id, step.title]));
  return (
    <section className="mt-3 grid gap-1.5" aria-label={t('workflows.steps')} data-testid="workflow-steps">
      <h4 className="text-xs font-medium text-(--color-text-tertiary)">{t('workflows.steps')}</h4>
      <ol className="grid gap-1">
        {run.steps.map((step) => {
          const status = stepStatus(step, run);
          return (
            <li key={step.id} className="flex items-baseline gap-2 text-xs">
              <span className={`size-1.5 shrink-0 self-center rounded-full ${DOT[status]}`} role="img" aria-label={t(`workflows.step.${status}`)} />
              <span className="text-(--color-text-primary)">{step.title}</span>
              <span className="text-(--color-text-tertiary)">
                {step.by}
                {step.needs.length > 0 && ` · ${t('workflows.after', { steps: step.needs.map((id) => titles.get(id) ?? id).join(', ') })}`}
              </span>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
