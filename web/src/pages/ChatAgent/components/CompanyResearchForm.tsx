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

/** A date `years` before an ISO day; 29 February falls back to the 28th. */
export function yearsBefore(day: string, years: number): string {
  const [y, m, d] = day.split('-').map(Number);
  const target = new Date(Date.UTC(y - years, m - 1, d));
  if (target.getUTCMonth() !== m - 1) target.setUTCDate(0);
  return target.toISOString().slice(0, 10);
}

/** Rough calendar span of a range, for the hint under the dates. */
export function rangeSpan(start: string, end: string): { quarters: number; years: number } {
  const [sy, sm, sd] = start.split('-').map(Number);
  const [ey, em, ed] = end.split('-').map(Number);
  const months = (ey - sy) * 12 + (em - sm) + (ed >= sd ? 0 : -1);
  return { quarters: Math.max(0, Math.floor((months + 1) / 3)), years: Math.max(0, Math.floor((months + 1) / 12)) };
}

export const RANGE_PRESETS = ['default', '1y', '2y', '3y', '5y', 'custom'] as const;
export type RangePreset = typeof RANGE_PRESETS[number];
const PRESET_YEARS: Partial<Record<RangePreset, number>> = { '1y': 1, '2y': 2, '3y': 3, '5y': 5 };

/** Why a chosen range cannot be used, or null. Mirrors the server's 1–10 year rule. */
export function rangeProblem(start: string, asOf: string): 'order' | 'short' | 'long' | null {
  if (!start || !asOf) return null;
  if (start >= asOf) return 'order';
  if (start > yearsBefore(asOf, 1)) return 'short';
  if (start < yearsBefore(asOf, 10)) return 'long';
  return null;
}

/** The version a review starts from: same company, later cutoff. */
export interface ResearchBase { threadId: string; company: ResearchCompany; asOf: string; start?: string | null; peers?: string[]; focus?: string; suggestedAsOf?: string | null }

export const MAX_PEERS = 4;

/** Peer tickers or CIKs typed in one field, separated by commas or spaces. */
export function splitPeers(text: string): string[] {
  return [...new Set(text.split(/[\s,，、;；]+/).map(item => item.trim().toUpperCase()).filter(Boolean))];
}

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
  const [fullResearch, setFullResearch] = useState(false);
  const [symbol, setSymbol] = useState('');
  const [asOf, setAsOf] = useState(() => base?.suggestedAsOf ?? todayInNewYork());
  // No start means the original window: the last 8 fiscal quarters (about two years).
  const [preset, setPreset] = useState<RangePreset>(() => (base?.start ? 'custom' : 'default'));
  const [rangeStart, setRangeStart] = useState(() => base?.start ?? '');
  const [focus, setFocus] = useState(base?.focus ?? '');
  const [identity, setIdentity] = useState(readIdentity);
  // A review inherits the base version's identity on the server, so it never has to ask.
  const [editingIdentity, setEditingIdentity] = useState(() => !base && !readIdentity());
  const [candidate, setCandidate] = useState<ResearchCompany | null>(base?.company ?? null);
  const [peersText, setPeersText] = useState('');
  const [peerCompanies, setPeerCompanies] = useState<ResearchCompany[]>([]);
  const [busy, setBusy] = useState<'resolve' | 'start' | null>(null);
  const [error, setError] = useState<{ field: 'symbol' | 'date' | 'range' | 'peers' | 'identity' | 'form'; text: string } | null>(null);

  const identityValid = identity.trim().length >= 3 && identity.includes('@');
  const earliest = base ? new Date(Date.parse(base.asOf) + 86400000).toISOString().slice(0, 10) : undefined;
  const dateValid = !!asOf && (!earliest || asOf >= earliest);
  const problem = rangeProblem(rangeStart, asOf);
  const span = asOf && rangeStart && !problem ? rangeSpan(rangeStart, asOf) : null;

  const choosePreset = (next: RangePreset) => {
    setPreset(next);
    setError(null);
    const years = PRESET_YEARS[next];
    if (next === 'default') setRangeStart('');
    else if (years) setRangeStart(yearsBefore(asOf, years));
    else if (!rangeStart) setRangeStart(yearsBefore(asOf, 2));
  };

  const changeAsOf = (value: string) => {
    setAsOf(value);
    setError(null);
    const years = PRESET_YEARS[preset];
    if (years && value) setRangeStart(yearsBefore(value, years));
  };

  const resolve = async () => {
    if (!symbol.trim()) { setError({ field: 'symbol', text: t('companyResearch.form.symbolRequired') }); return; }
    if (!identityValid) { setEditingIdentity(true); setError({ field: 'identity', text: t('companyResearch.form.identityRequired') }); return; }
    const peerSymbols = splitPeers(peersText);
    if (peerSymbols.length > MAX_PEERS) { setError({ field: 'peers', text: t('companyResearch.form.peers.tooMany', { count: MAX_PEERS }) }); return; }
    setBusy('resolve'); setError(null);
    try {
      const found = await resolveResearchCompany(symbol.trim(), identity.trim());
      if (found.length === 0) { setError({ field: 'symbol', text: t('companyResearch.form.notFound') }); return; }
      if (found.length > 1) { setError({ field: 'symbol', text: t('companyResearch.ambiguous') }); return; }
      if (found[0].filer === 'foreign') { setError({ field: 'symbol', text: t('companyResearch.form.foreign', { name: found[0].name }) }); return; }
      const peers: ResearchCompany[] = [];
      for (const peer of peerSymbols) {
        const matches = await resolveResearchCompany(peer, identity.trim());
        if (matches.length !== 1) { setError({ field: 'peers', text: t('companyResearch.form.peers.notFound', { symbol: peer }) }); return; }
        if (matches[0].filer === 'foreign') { setError({ field: 'peers', text: t('companyResearch.form.foreign', { name: matches[0].name }) }); return; }
        if (matches[0].cik === found[0].cik || peers.some(p => p.cik === matches[0].cik)) continue;
        peers.push(matches[0]);
      }
      setPeerCompanies(peers);
      setCandidate(found[0]);
      rememberIdentity(identity.trim());
    } catch {
      setError({ field: 'form', text: t('companyResearch.form.secUnavailable') });
    } finally { setBusy(null); }
  };

  const start = async () => {
    if (!candidate) return;
    if (!dateValid) { setError({ field: 'date', text: t('companyResearch.form.dateAfterBase', { date: base?.asOf }) }); return; }
    if (problem) { setError({ field: 'range', text: t(`companyResearch.form.range.${problem}`) }); return; }
    if (!identityValid && !base) { setEditingIdentity(true); setError({ field: 'identity', text: t('companyResearch.form.identityRequired') }); return; }
    setBusy('start'); setError(null);
    try {
      if (identityValid) rememberIdentity(identity.trim());
      const peers = base ? (base.peers ?? []) : peerCompanies.map(p => p.cik);
      const spec = { ...(fullResearch ? { full_research: true } : {}), cik: candidate.cik, as_of: asOf, focus: focus.trim(), ...(rangeStart ? { start: rangeStart } : {}), ...(peers.length ? { peers } : {}) };
      const period = rangeStart ? t('companyResearch.rangeText', { start: rangeStart, end: asOf }) : asOf;
      const short = candidate.ticker || candidate.name;
      const named = candidate.ticker ? `${candidate.name} (${candidate.ticker}, CIK ${candidate.cik})` : `${candidate.name} (CIK ${candidate.cik})`;
      const thread = await createThreadWithTitle({
        workspaceId,
        firstQuery: '',
        title: `${short}${peerCompanies.length ? ` vs ${peerCompanies.map(p => p.ticker || p.name).join(', ')}` : ''} · ${period}${base ? ` · ${t('companyResearch.review')}` : ''}`,
        companyResearch: spec,
        ...(identityValid ? { companyResearchIdentity: identity.trim() } : {}),
        ...(base ? { companyResearchBase: base.threadId } : {}),
      });
      onOpenChange(false);
      navigate(`/chat/t/${thread.thread_id}`, { state: { workspaceId, skills: ['company-research'], initialMessage: (rangeStart
        ? t('companyResearch.form.openingMessageRange', { company: named, start: rangeStart, date: asOf })
        : t('companyResearch.form.openingMessage', { company: named, date: asOf }))
        + (peers.length ? ' ' + t('companyResearch.form.peers.opening', { count: peers.length }) : '') } });
    } catch (err) {
      setError({ field: 'form', text: err instanceof Error ? err.message : String(err) });
    } finally { setBusy(null); }
  };

  const submit = (e: FormEvent) => {
    e.preventDefault();
    void (candidate ? start() : resolve());
  };

  const fieldError = (field: 'symbol' | 'date' | 'range' | 'peers' | 'identity') => error?.field === field
    ? <p id={`${ids}-${field}-error`} role="alert" className="text-xs font-normal text-(--color-loss)">{error.text}</p>
    : null;

  return (
    <DialogContent className="max-h-[85dvh] w-[min(92vw,30rem)] overflow-x-hidden overflow-y-auto">
      <DialogHeader>
        <DialogTitle>{base ? t('companyResearch.form.reviewTitle') : t('companyResearch.title')}</DialogTitle>
        <DialogDescription>{base ? t('companyResearch.form.reviewHint', { date: base.asOf }) : t('companyResearch.form.hint')}</DialogDescription>
      </DialogHeader>
      <form className="grid min-w-0 grid-cols-[minmax(0,1fr)] gap-4 px-1 pb-1" onSubmit={submit} noValidate>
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
        {base ? null : (
          <label className={LABEL}>
            {t('companyResearch.form.peers.label')}
            <Input
              value={peersText}
              placeholder={t('companyResearch.form.peers.placeholder')}
              aria-invalid={error?.field === 'peers'}
              aria-describedby={error?.field === 'peers' ? `${ids}-peers-error` : undefined}
              onChange={e => { setPeersText(e.target.value); setCandidate(null); setPeerCompanies([]); setError(null); }}
            />
            <span className="text-xs font-normal text-(--color-text-tertiary)">{t('companyResearch.form.peers.hint', { count: MAX_PEERS })}</span>
            {fieldError('peers')}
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
        {candidate && peerCompanies.length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5 text-xs text-(--color-text-tertiary)" data-testid="research-peers">
            <span>{t('companyResearch.form.peers.confirmed')}</span>
            {peerCompanies.map(peer => (
              <span key={peer.cik} className="rounded-full border border-(--color-border-subtle) bg-(--color-bg-subtle) px-2 py-0.5 text-(--color-text-secondary)">
                {peer.ticker || peer.name}
              </span>
            ))}
          </div>
        )}
        <label className={LABEL}>
          {t('companyResearch.date')}
          <Input
            type="date"
            required
            value={asOf}
            min={earliest}
            aria-invalid={error?.field === 'date'}
            onChange={e => changeAsOf(e.target.value)}
          />
          <span className="text-xs font-normal text-(--color-text-tertiary)">{t('companyResearch.form.dateHint')}</span>
          {!dateValid && <span role="alert" className="text-xs text-(--color-loss)">{earliest ? t('companyResearch.earliest', { date: earliest }) : t('companyResearch.needDate')}</span>}
          {fieldError('date')}
        </label>
        <fieldset className="grid gap-1.5" data-testid="research-range">
          <legend className="mb-1.5 text-sm font-medium text-(--color-text-secondary)">{t('companyResearch.form.range.label')}</legend>
          <div className="flex flex-wrap gap-1.5" role="radiogroup" aria-label={t('companyResearch.form.range.label')}>
            {RANGE_PRESETS.map(item => (
              <button
                key={item}
                type="button"
                role="radio"
                aria-checked={preset === item}
                disabled={!asOf}
                onClick={() => choosePreset(item)}
                className={cn(
                  'rounded-full border px-2.5 py-0.5 text-xs transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                  preset === item
                    ? 'border-(--color-accent-primary) bg-(--color-accent-soft) text-(--color-text-primary)'
                    : 'border-(--color-border-subtle) text-(--color-text-tertiary) hover:text-(--color-text-secondary)',
                )}
              >
                {t(`companyResearch.form.range.${item}`)}
              </button>
            ))}
          </div>
          {preset !== 'default' && (
            <label className="grid gap-1 text-xs font-normal text-(--color-text-tertiary)">
              {t('companyResearch.form.range.start')}
              <Input
                type="date"
                value={rangeStart}
                max={asOf}
                aria-invalid={error?.field === 'range'}
                aria-describedby={error?.field === 'range' ? `${ids}-range-error` : undefined}
                onChange={e => { setRangeStart(e.target.value); setPreset('custom'); setError(null); }}
              />
            </label>
          )}
          <span className="text-xs font-normal text-(--color-text-tertiary)" data-testid="research-range-hint">
            {span
              ? t('companyResearch.form.range.span', { start: rangeStart, end: asOf, quarters: span.quarters, years: span.years })
              : t('companyResearch.form.range.defaultHint')}
          </span>
          {problem && error?.field !== 'range' && (
            <p className="text-xs font-normal text-(--color-loss)">{t(`companyResearch.form.range.${problem}`)}</p>
          )}
          {fieldError('range')}
        </fieldset>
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
        {base && <label className="flex items-center gap-2 text-sm text-(--color-text-secondary)">
          <input type="checkbox" checked={fullResearch} onChange={e => setFullResearch(e.target.checked)} />
          {t('companyResearch.fullMode')}
        </label>}
        <Button type="submit" disabled={busy !== null || !asOf} className={cn('w-full gap-2')}>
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
