import { useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowLeft, Loader2, Trash2, Workflow } from 'lucide-react';
import { useState, type FormEvent } from 'react';
import { useTranslation } from 'react-i18next';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import { cn } from '@/lib/utils';
import {
  deleteWorkflow, listWorkflows, readWorkflow, rehearseWorkflow,
  type ParamSchema, type Rehearsal, type WorkflowEntry, type WorkflowStart,
} from '../utils/api/workflows';

const KEY = ['workflows'] as const;
const LABEL = 'grid gap-1.5 text-sm font-medium text-(--color-text-secondary)';
const HINT = 'text-xs font-normal text-(--color-text-tertiary)';

type Values = Record<string, string>;

/** The params a form's text fields stand for; `problem` names the first bad field. */
export function readParams(schema: ParamSchema, values: Values): { params: Record<string, unknown>; problem?: string } {
  const params: Record<string, unknown> = {};
  for (const [key, field] of Object.entries(schema.properties ?? {})) {
    const text = (values[key] ?? '').trim();
    if (!text) {
      if (schema.required?.includes(key)) return { params, problem: key };
      continue;
    }
    if (field.type === 'integer' || field.type === 'number') {
      const value = Number(text);
      if (!Number.isFinite(value) || (field.type === 'integer' && !Number.isInteger(value))) return { params, problem: key };
      params[key] = value;
    } else if (field.type === 'boolean') {
      params[key] = text === 'true';
    } else if (field.type === 'array' || field.type === 'object') {
      try {
        params[key] = JSON.parse(text);
      } catch {
        // A plain list reads as one item a line, which is how people write one.
        if (field.type !== 'array') return { params, problem: key };
        params[key] = text.split('\n').map(line => line.trim()).filter(Boolean);
      }
    } else {
      params[key] = text;
    }
  }
  return { params };
}

function ParamField({ name, field, required, value, onChange }: {
  name: string; field: ParamSchema; required: boolean; value: string; onChange: (value: string) => void;
}) {
  const options = field.enum?.map(String) ?? (field.type === 'boolean' ? ['true', 'false'] : null);
  const long = !options && field.type !== 'integer' && field.type !== 'number';
  return (
    <label className={LABEL}>
      <span>{name}{required && <span aria-hidden className="text-(--color-loss)"> *</span>}</span>
      {options ? (
        <select
          value={value} required={required} onChange={e => onChange(e.target.value)}
          className="h-9 rounded-md border border-(--color-border-default) bg-(--color-bg-input) px-2 text-sm font-normal text-(--color-text-primary)"
        >
          <option value="">—</option>
          {options.map(option => <option key={option} value={option}>{option}</option>)}
        </select>
      ) : long ? (
        <Textarea rows={2} value={value} required={required} onChange={e => onChange(e.target.value)} />
      ) : (
        <Input inputMode="decimal" value={value} required={required} onChange={e => onChange(e.target.value)} />
      )}
      {field.description && <span className={HINT}>{field.description}</span>}
    </label>
  );
}

function WorkflowForm({ entry, onBack, onStart }: { entry: WorkflowEntry; onBack: () => void; onStart: (start: WorkflowStart) => void }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [values, setValues] = useState<Values>({});
  const [problem, setProblem] = useState<string | null>(null);
  const [rehearsal, setRehearsal] = useState<Rehearsal | null>(null);
  const [source, setSource] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const fields = Object.entries(entry.params.properties ?? {});

  const filled = (): Record<string, unknown> | null => {
    const read = readParams(entry.params, values);
    setProblem(read.problem ? t('workflows.badField', { field: read.problem }) : null);
    return read.problem ? null : read.params;
  };
  const attempt = async (work: () => Promise<void>) => {
    setBusy(true);
    try {
      await work();
    } catch (error) {
      const detail = (error as { response?: { data?: { detail?: unknown } } }).response?.data?.detail;
      setProblem(typeof detail === 'string' ? detail : t('workflows.failed'));
    } finally {
      setBusy(false);
    }
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const params = filled();
    if (params) onStart({ name: entry.name, ...(Object.keys(params).length ? { params } : {}) });
  };

  return (
    <form className="grid min-w-0 gap-4 px-1 pb-1" onSubmit={submit} noValidate>
      <button type="button" onClick={onBack} className="tap-target inline-flex w-fit items-center gap-1 text-xs text-(--color-text-tertiary) hover:text-(--color-text-secondary)">
        <ArrowLeft className="size-3" aria-hidden />{t('workflows.all')}
      </button>
      <p className="text-sm text-(--color-text-secondary)">{entry.use_when || entry.description}</p>
      {fields.map(([name, field]) => (
        <ParamField
          key={name} name={name} field={field} required={!!entry.params.required?.includes(name)}
          value={values[name] ?? ''} onChange={value => { setValues(prev => ({ ...prev, [name]: value })); setProblem(null); }}
        />
      ))}
      {problem && <p role="alert" className="text-sm text-(--color-loss)">{problem}</p>}
      {rehearsal && (
        <div data-testid="workflow-rehearsal" className="grid gap-1 rounded-lg border border-(--color-border-subtle) px-3 py-2.5 text-xs text-(--color-text-secondary)">
          <p>{rehearsal.ok
            ? t('workflows.rehearsed', { count: rehearsal.dispatches ?? 0, max: rehearsal.max_dispatches ?? 0, layers: rehearsal.layers ?? 0 })
            : t('workflows.rehearsalFailed', { error: rehearsal.error })}</p>
          {(rehearsal.steps ?? []).slice(0, 12).map(step => <p key={step} className="text-(--color-text-tertiary)">{step}</p>)}
        </div>
      )}
      {source !== null && (
        <pre className="max-h-64 overflow-auto rounded-lg border border-(--color-border-subtle) p-3 text-xs whitespace-pre-wrap text-(--color-text-secondary)">{source}</pre>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" disabled={busy}>{t('workflows.start')}</Button>
        {!entry.permissions.includes('research.produce') && (
          <Button type="button" variant="outline" disabled={busy} onClick={() => { const params = filled(); if (params) void attempt(async () => setRehearsal(await rehearseWorkflow(entry.name, params))); }}>
            {t('workflows.rehearse')}
          </Button>
        )}
        <Button type="button" variant="ghost" disabled={busy} onClick={() => source !== null ? setSource(null) : void attempt(async () => setSource((await readWorkflow(entry.name)).content))}>
          {t(source !== null ? 'workflows.hideSource' : 'workflows.showSource')}
        </Button>
        {busy && <Loader2 className="size-4 animate-spin text-(--color-text-tertiary)" aria-hidden />}
        {entry.source === 'saved' && (
          <Button
            type="button" variant="ghost" disabled={busy} className="ml-auto gap-1 text-(--color-loss)"
            onClick={() => confirming
              ? void attempt(async () => { await deleteWorkflow(entry.name); await queryClient.invalidateQueries({ queryKey: KEY }); onBack(); })
              : setConfirming(true)}
          >
            <Trash2 className="size-3.5" aria-hidden />{t(confirming ? 'workflows.confirmDelete' : 'workflows.delete')}
          </Button>
        )}
      </div>
    </form>
  );
}

/** Every workflow the user can run here, and a form made from its params. A
 *  company research has a form and a card of its own. */
export function WorkflowDialog({ onStart }: { onStart: (start: WorkflowStart) => void }) {
  const { t } = useTranslation();
  const { data, isLoading, isError } = useQuery({ queryKey: KEY, queryFn: listWorkflows, staleTime: 10_000 });
  const [chosen, setChosen] = useState<WorkflowEntry | null>(null);
  const shown = (data ?? []).filter(entry => entry.valid !== false && entry.where !== 'research');
  return (
    <DialogContent className="max-h-[85dvh] w-[min(92vw,34rem)] overflow-x-hidden overflow-y-auto">
      <DialogHeader>
        <DialogTitle>{chosen ? chosen.name : t('workflows.title')}</DialogTitle>
        <DialogDescription>{chosen ? t(`workflows.source.${chosen.source}`) : t('workflows.hint')}</DialogDescription>
      </DialogHeader>
      {chosen ? <WorkflowForm key={chosen.name} entry={chosen} onBack={() => setChosen(null)} onStart={onStart} /> : (
        <ul className="grid gap-1.5 px-1 pb-1">
          {isLoading && <li className={HINT}>{t('workflows.loading')}</li>}
          {isError && <li role="alert" className="text-sm text-(--color-loss)">{t('workflows.failed')}</li>}
          {shown.map(entry => (
            <li key={entry.name}>
              <button
                type="button" onClick={() => setChosen(entry)}
                className={cn(
                  'grid w-full gap-1 rounded-lg border border-(--color-border-subtle) px-3 py-2.5 text-left transition-colors',
                  'hover:bg-(--color-bg-elevated) focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                )}
              >
                <span className="flex items-baseline justify-between gap-2">
                  <span className="truncate text-sm font-medium text-(--color-text-primary)">{entry.name}</span>
                  <span className={cn(HINT, 'shrink-0')}>{t(`workflows.source.${entry.source}`)}</span>
                </span>
                <span className="line-clamp-2 text-xs text-(--color-text-tertiary)">{entry.use_when || entry.description}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </DialogContent>
  );
}

export default function WorkflowLauncher({ onStart }: { onStart: (start: WorkflowStart) => void }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <button type="button" className="inline-flex items-center gap-1 rounded-full bg-(--color-bg-tag) px-3 py-1 text-xs text-(--color-text-tertiary) transition-colors hover:bg-(--color-bg-elevated) hover:text-(--color-text-secondary) focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
          <Workflow className="size-3" aria-hidden />{t('workflows.title')}
        </button>
      </DialogTrigger>
      {open && <WorkflowDialog onStart={start => { setOpen(false); onStart(start); }} />}
    </Dialog>
  );
}
