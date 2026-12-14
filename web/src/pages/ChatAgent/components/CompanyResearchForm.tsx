import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import { cn } from '@/lib/utils';
import { Building2, Check, Loader2, Pencil } from 'lucide-react';
import { useId, useState, type FormEvent } from 'react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router';
import { resolveResearchCompany, type ResearchCompany } from '../utils/api/companyResearch';
import { createThreadWithTitle } from '../utils/api/threads';

const IDENTITY_KEY = 'finworkbench.secIdentity';

function readIdentity(): string {
  try { return localStorage.getItem(IDENTITY_KEY) ?? ''; } catch { return ''; }
}

function rememberIdentity(value: string) {
  try { localStorage.setItem(IDENTITY_KEY, value); } catch { /* private mode: asked again next time */ }
}

function todayInNewYork() {
  return new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date());
}

/** The version a review starts from: same company, later cutoff. */
export interface ResearchBase { threadId: string; company: ResearchCompany; asOf: string }

interface DialogProps {
  workspaceId: string;
  onOpenChange: (open: boolean) => void;
  base?: ResearchBase;
}

const LABEL = 'grid gap-1.5 text-sm font-medium text-(--color-text-secondary)';

export function CompanyResearchDialog({ workspaceId, onOpenChange, base }: DialogProps) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const ids = useId();
  const [symbol, setSymbol] = useState('');
  const [asOf, setAsOf] = useState(todayInNewYork);
  const [focus, setFocus] = useState('');
  const [identity, setIdentity] = useState(readIdentity);
  // A review inherits the base version's identity on the server, so it never has to ask.
  const [editingIdentity, setEditingIdentity] = useState(() => !base && !readIdentity());
  const [candidate, setCandidate] = useState<ResearchCompany | null>(base?.company ?? null);
  const [busy, setBusy] = useState<'resolve' | 'start' | null>(null);
  const [error, setError] = useState<{ field: 'symbol' | 'date' | 'identity' | 'form'; text: string } | null>(null);

  const identityValid = identity.trim().length >= 3 && identity.includes('@');
  const dateValid = !base || asOf > base.asOf;

  const resolve = async () => {
    if (!symbol.trim()) { setError({ field: 'symbol', text: t('companyResearch.form.symbolRequired') }); return; }
    if (!identityValid) { setEditingIdentity(true); setError({ field: 'identity', text: t('companyResearch.form.identityRequired') }); return; }
    setBusy('resolve'); setError(null);
    try {
      const found = await resolveResearchCompany(symbol.trim(), identity.trim());
      if (found.length === 0) setError({ field: 'symbol', text: t('companyResearch.form.notFound') });
      else if (found.length > 1) setError({ field: 'symbol', text: t('companyResearch.ambiguous') });
      else { setCandidate(found[0]); rememberIdentity(identity.trim()); }
    } catch {
      setError({ field: 'form', text: t('companyResearch.form.secUnavailable') });
    } finally { setBusy(null); }
  };

  const start = async () => {
    if (!candidate) return;
    if (!dateValid) { setError({ field: 'date', text: t('companyResearch.form.dateAfterBase', { date: base?.asOf }) }); return; }
    if (!identityValid && !base) { setEditingIdentity(true); setError({ field: 'identity', text: t('companyResearch.form.identityRequired') }); return; }
    setBusy('start'); setError(null);
    try {
      if (identityValid) rememberIdentity(identity.trim());
      const spec = { cik: candidate.cik, as_of: asOf, focus: focus.trim() };
      const short = candidate.ticker || candidate.name;
      const named = candidate.ticker ? `${candidate.name} (${candidate.ticker}, CIK ${candidate.cik})` : `${candidate.name} (CIK ${candidate.cik})`;
      const thread = await createThreadWithTitle({
        workspaceId,
        firstQuery: '',
        title: `${short} · ${asOf}${base ? ` · ${t('companyResearch.review')}` : ''}`,
        companyResearch: spec,
        ...(identityValid ? { companyResearchIdentity: identity.trim() } : {}),
        ...(base ? { companyResearchBase: base.threadId } : {}),
      });
      onOpenChange(false);
      navigate(`/chat/t/${thread.thread_id}`, { state: { workspaceId, skills: ['company-research'], initialMessage: t('companyResearch.form.openingMessage', { company: named, date: asOf }) } });
    } catch (err) {
      setError({ field: 'form', text: err instanceof Error ? err.message : String(err) });
    } finally { setBusy(null); }
  };

  const submit = (e: FormEvent) => {
    e.preventDefault();
    void (candidate ? start() : resolve());
  };

  const fieldError = (field: 'symbol' | 'date' | 'identity') => error?.field === field
    ? <p id={`${ids}-${field}-error`} role="alert" className="text-xs font-normal text-(--color-loss)">{error.text}</p>
    : null;

  return (
    <DialogContent className="max-h-[85dvh] w-[min(92vw,30rem)] overflow-y-auto">
      <DialogHeader>
        <DialogTitle>{base ? t('companyResearch.form.reviewTitle') : t('companyResearch.title')}</DialogTitle>
        <DialogDescription>{base ? t('companyResearch.form.reviewHint', { date: base.asOf }) : t('companyResearch.form.hint')}</DialogDescription>
      </DialogHeader>
      <form className="grid gap-4 px-1 pb-1" onSubmit={submit} noValidate>
        {base ? null : (
          <label className={LABEL}>
            {t('companyResearch.symbol')}
            <Input
                autoFocus
                value={symbol}
                placeholder="AAPL / 0000320193"
                aria-invalid={error?.field === 'symbol'}
                aria-describedby={error?.field === 'symbol' ? `${ids}-symbol-error` : undefined}
                onChange={e => { setSymbol(e.target.value); setCandidate(null); setError(null); }}
            />
            {fieldError('symbol')}
          </label>
        )}
        {candidate && (
          <div className="flex items-center gap-3 rounded-lg border border-(--color-border-subtle) bg-(--color-bg-subtle) px-3 py-2.5" data-testid="research-candidate">
            <Building2 className="size-4 shrink-0 text-(--color-text-tertiary)" aria-hidden />
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm font-medium text-(--color-text-primary)">{candidate.name}</p>
              <p className="text-xs text-(--color-text-tertiary)">{candidate.ticker ? `${candidate.ticker} · ` : ""}CIK {candidate.cik}</p>
            </div>
            <Check className="size-4 shrink-0 text-(--color-success)" aria-label={t('companyResearch.form.confirmed')} />
          </div>
        )}
        <label className={LABEL}>
          {t('companyResearch.date')}
          <Input
            type="date"
            required
            value={asOf}
            min={base?.asOf}
            aria-invalid={error?.field === 'date'}
            onChange={e => { setAsOf(e.target.value); setError(null); }}
          />
          <span className="text-xs font-normal text-(--color-text-tertiary)">{t('companyResearch.form.dateHint')}</span>
          {fieldError('date')}
        </label>
        <label className={LABEL}>
          {t('companyResearch.focus')}
          <Textarea rows={2} value={focus} maxLength={2000} placeholder={t('companyResearch.form.focusPlaceholder')} onChange={e => setFocus(e.target.value)} />
        </label>
        {editingIdentity ? (
          <label className={LABEL}>
            {t('companyResearch.identity')}
            <Input
              value={identity}
              placeholder={t('companyResearch.form.identityPlaceholder')}
              aria-invalid={error?.field === 'identity'}
              onChange={e => { setIdentity(e.target.value); setError(null); }}
            />
            <span className="text-xs font-normal text-(--color-text-tertiary)">{t('companyResearch.form.identityHint')}</span>
            {fieldError('identity')}
          </label>
        ) : (
          <div className="flex items-center justify-between gap-2 text-xs text-(--color-text-tertiary)">
            <span className="truncate">{t(identityValid ? 'companyResearch.form.identitySaved' : 'companyResearch.form.identityInherited')}</span>
            <button type="button" className="tap-target inline-flex items-center gap-1 rounded px-1 text-(--color-text-secondary) hover:text-(--color-text-primary)" onClick={() => setEditingIdentity(true)}>
              <Pencil className="size-3" aria-hidden />{t('companyResearch.form.change')}
            </button>
          </div>
        )}
        {error?.field === 'form' && <p role="alert" className="rounded-md bg-(--color-loss-soft) px-3 py-2 text-sm text-(--color-loss)">{error.text}</p>}
        <Button type="submit" disabled={busy !== null} className={cn('w-full gap-2')}>
          {busy && <Loader2 className="size-4 animate-spin" aria-hidden />}
          {candidate ? (base ? t('companyResearch.form.startReview') : t('companyResearch.start')) : t('companyResearch.resolve')}
        </Button>
      </form>
    </DialogContent>
  );
}

export default function CompanyResearchForm({ workspaceId }: { workspaceId: string }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <button type="button" className="inline-flex items-center gap-1 rounded-full bg-(--color-bg-tag) px-3 py-1 text-xs text-(--color-text-tertiary) transition-colors hover:bg-(--color-bg-elevated) hover:text-(--color-text-secondary) focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
          <Building2 className="size-3" aria-hidden />{t('companyResearch.title')}
        </button>
      </DialogTrigger>
      {open && <CompanyResearchDialog workspaceId={workspaceId} onOpenChange={setOpen} />}
    </Dialog>
  );
}
