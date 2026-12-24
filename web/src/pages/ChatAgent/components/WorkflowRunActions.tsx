import { useMemo, useState, type FormEvent } from 'react';
import { useTranslation } from 'react-i18next';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import type { WorkflowRunState } from '../session/subagents/workflowRunState';
import type { WorkflowStart } from '../utils/api/workflows';

interface Question { key: string; question: string; options: string[] }

/** The question a run stopped on (`needs_input`), from its result. */
export function pendingQuestion(resultPreview: string | null | undefined): Question | null {
  if (!resultPreview) return null;
  try {
    const result = JSON.parse(resultPreview);
    if (result?.status !== 'needs_input' || typeof result.key !== 'string') return null;
    return { key: result.key, question: String(result.question ?? ''), options: Array.isArray(result.options) ? result.options.map(String) : [] };
  } catch {
    return null;
  }
}

/** Runs written for one request: worth keeping under a name when they worked. */
const KEEPABLE = new Set(['inline', 'file']);

/**
 * What a person can do with a run from its own view: add a requirement while
 * it goes on, answer the question it stopped on, take it up where it failed,
 * or keep it as a workflow.
 */
export default function WorkflowRunActions({ run, taskId, onSteer, onStart, onSave }: {
  run: WorkflowRunState;
  taskId: string;
  onSteer?: (text: string) => Promise<unknown>;
  onStart?: (start: WorkflowStart) => void;
  onSave?: (message: string) => void;
}) {
  const { t } = useTranslation();
  const [text, setText] = useState('');
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const question = useMemo(() => run.status === 'completed' ? pendingQuestion(run.resultPreview) : null, [run.status, run.resultPreview]);

  if (run.status === 'running') {
    if (!onSteer) return null;
    const submit = (event: FormEvent) => {
      event.preventDefault();
      const message = text.trim();
      if (!message || busy) return;
      setBusy(true);
      onSteer(message)
        .then(() => { setText(''); setNote(t('workflows.steered')); })
        .catch((error: { response?: { data?: { detail?: unknown } } }) => {
          const detail = error?.response?.data?.detail;
          setNote(typeof detail === 'string' ? detail : t('workflows.steerFailed'));
        })
        .finally(() => setBusy(false));
    };
    return (
      <form onSubmit={submit} className="mt-3 grid gap-1.5">
        <div className="flex gap-2">
          <Input value={text} aria-label={t('workflows.steer')} placeholder={t('workflows.steerPlaceholder')} onChange={e => setText(e.target.value)} />
          <Button type="submit" variant="outline" disabled={busy || !text.trim()}>{t('workflows.steer')}</Button>
        </div>
        {note && <p role="status" className="text-xs text-(--color-text-tertiary)">{note}</p>}
      </form>
    );
  }

  if (question && onStart) {
    const answer = (value: string) => onStart({ resume_from: taskId, answers: { [question.key]: value } });
    return (
      <form
        data-testid="workflow-question" className="mt-3 grid gap-2 rounded-lg border border-(--color-border-default) px-3 py-2.5"
        onSubmit={event => { event.preventDefault(); if (text.trim()) answer(text.trim()); }}
      >
        <p className="text-sm text-(--color-text-primary)">{question.question}</p>
        {question.options.length > 0 && (
          <div className="flex flex-wrap gap-2">
            {question.options.map(option => <Button key={option} type="button" variant="outline" onClick={() => answer(option)}>{option}</Button>)}
          </div>
        )}
        <div className="flex gap-2">
          <Input value={text} aria-label={t('workflows.answer')} placeholder={t('workflows.answerPlaceholder')} onChange={e => setText(e.target.value)} />
          <Button type="submit" disabled={!text.trim()}>{t('workflows.answer')}</Button>
        </div>
      </form>
    );
  }

  const resumable = run.status !== 'completed' && run.name !== 'company-research' && onStart;
  const keepable = run.status === 'completed' && onSave && (run.name === 'team' || KEEPABLE.has(run.source ?? ''));
  if (!resumable && !keepable) return null;
  return (
    <div className="mt-3 flex flex-wrap gap-2">
      {resumable && <Button variant="outline" onClick={() => onStart({ resume_from: taskId })}>{t('workflows.resume')}</Button>}
      {keepable && <Button variant="outline" onClick={() => onSave(t('workflows.saveMessage', { id: taskId }))}>{t('workflows.save')}</Button>}
    </div>
  );
}
