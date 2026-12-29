import { useServedHtml } from './viewers/html/useServedHtml';
import { exportServedPdf } from './viewers/html/useHtmlActions';
import { Button } from '@/components/ui/button';
import { Dialog } from '@/components/ui/dialog';
import { DropdownMenu, DropdownMenuCheckboxItem, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { useLocale } from '@/hooks/useLocale';
import { compactNumber, percent, percent1 } from '@/lib/format';
import { queryKeys } from '@/lib/queryKeys';
import { cn } from '@/lib/utils';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, Bell, Check, ChevronDown, CircleAlert, Download, FileText, FileSignature, GitCompareArrows, History, Loader2, MoreHorizontal, RefreshCw, X } from 'lucide-react';
import { useRef, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router';
import {
  decideJudgments,
  getResearchDelivery,
  dismissResearchAlert,
  getResearchUpdates,
  getResearchVersions,
  getJudgmentTimeline,
  type Decision,
  type JudgmentLine,
  type ResearchUpdates,
  type JudgmentItem,
  type ResearchComparison,
  type ResearchDelivery,
  type ResearchJudgments,
  type ResearchPeerRow,
  type ResearchQuality,
  type ResearchRunLedger,
  type ResearchValuation, type ResearchFundamentals, type ResearchIndustry,
  type ResearchState,
  type ResearchStepName,
} from '../utils/api/companyResearch';
import { fiscalYear } from '../utils/fiscalYear';
import { createThreadWithTitle } from '../utils/api/threads';
import { triggerFileDownload } from '../utils/api/files';
import { usePreferences } from '@/hooks/usePreferences';
import { useUpdatePreferences } from '@/hooks/useUpdatePreferences';
import { CompanyResearchDialog } from './CompanyResearchForm';
import { describeIssue } from './companyResearch/issues';

const RATIOS = new Set(['net_margin', 'revenue_growth', 'debt_ratio', 'cash_conversion', 'gross_margin', 'operating_margin', 'roe']);
const STEPS: ResearchStepName[] = ['collect', 'prepare', 'analysis', 'finalize'];
const PEER_STEPS: ResearchStepName[] = ['collect', 'peers', 'prepare', 'analysis', 'finalize'];
const PRIMARY_FILES = ['report.html', 'research.xlsx'];
const FILE_ORDER = ['report.html', 'research.xlsx', 'judgments.json', 'comparison.json', 'analysis.json', 'metrics.json', 'quarters.json', 'observations.json', 'sources.json', 'validation.json', 'calculate.py'];

const STATE_TONE: Record<ResearchState, string> = {
  pending: 'bg-(--color-bg-tag) text-(--color-text-secondary)',
  running: 'bg-(--color-info-soft) text-(--color-info)',
  partial: 'bg-(--color-success-soft) text-(--color-success)',
  blocked: 'bg-(--color-warning-soft) text-(--color-warning)',
  failed: 'bg-(--color-loss-soft) text-(--color-loss)',
  invalid: 'bg-(--color-loss-soft) text-(--color-loss)',
};

const VERDICT_TONE: Record<string, string> = {
  support: 'border-(--color-success)/40 bg-(--color-success-soft) text-(--color-success)',
  weaken: 'border-(--color-loss)/40 bg-(--color-loss-soft) text-(--color-loss)',
  mixed: 'border-(--color-warning)/40 bg-(--color-warning-soft) text-(--color-warning)',
  insufficient: 'border-(--color-border-default) bg-(--color-bg-tag) text-(--color-text-secondary)',
};

type Tab = 'overview' | 'quality' | 'peers' | 'changes' | 'judgments' | 'files';

function seconds(value: number | undefined, locale: string) {
  if (value === undefined) return null;
  return value >= 60 ? `${compactNumber(value / 60, locale)} min` : `${Math.round(value)} s`;
}

function Stepper({ data }: { data: ResearchDelivery }) {
  const { t } = useTranslation();
  const locale = useLocale();
  const steps = data.progress?.steps ?? {};
  const order = data.spec.peers?.length || steps.peers ? PEER_STEPS : STEPS;
  const awaiting = (data.judgments?.items.length ?? 0) > 0 && data.judgments!.items.some(i => !data.judgments!.decisions[i.id]);
  return (
    <ol className={cn('grid grid-cols-2 gap-2', order === PEER_STEPS ? '@lg:grid-cols-3 @3xl:grid-cols-6' : '@lg:grid-cols-3 @2xl:grid-cols-5')} aria-label={t('companyResearch.stepsLabel')}>
      {order.map(name => {
        const step = steps[name];
        const status = step?.status ?? (data.progress ? 'waiting' : (data.files?.length ? 'done' : 'waiting'));
        return (
          <li key={name} className="flex items-center gap-2 rounded-lg border border-(--color-border-subtle) px-2.5 py-2" data-status={status}>
            <span className={cn('flex size-5 shrink-0 items-center justify-center rounded-full text-[10px]',
              status === 'done' && 'bg-(--color-success-soft) text-(--color-success)',
              status === 'running' && 'bg-(--color-info-soft) text-(--color-info)',
              status === 'failed' && 'bg-(--color-loss-soft) text-(--color-loss)',
              (status === 'waiting' || status === 'skipped') && 'bg-(--color-bg-tag) text-(--color-text-quaternary)')}>
              {status === 'done' ? <Check className="size-3" aria-hidden /> : status === 'running' ? <Loader2 className="size-3 animate-spin" aria-hidden /> : status === 'failed' ? <X className="size-3" aria-hidden /> : order.indexOf(name) + 1}
            </span>
            <span className="min-w-0">
              <span className="block truncate text-xs font-medium text-(--color-text-primary)">{t(`companyResearch.step.${name}`)}</span>
              <span className="block text-[11px] text-(--color-text-tertiary)">{seconds(step?.duration_s, locale) ?? t(`companyResearch.stepStatus.${status}`)}</span>
            </span>
          </li>
        );
      })}
      <li className="col-span-2 flex items-center gap-2 rounded-lg border border-dashed border-(--color-border-subtle) px-2.5 py-2 sm:col-span-1" data-status={awaiting ? 'waiting' : 'done'}>
        <span className={cn('flex size-5 shrink-0 items-center justify-center rounded-full text-[10px]', awaiting ? 'bg-(--color-warning-soft) text-(--color-warning)' : 'bg-(--color-bg-tag) text-(--color-text-quaternary)')}>{awaiting ? '!' : <Check className="size-3" aria-hidden />}</span>
        <span className="min-w-0">
          <span className="block truncate text-xs font-medium text-(--color-text-primary)">{t('companyResearch.step.confirm')}</span>
          <span className="block text-[11px] text-(--color-text-tertiary)">{awaiting ? t('companyResearch.stepStatus.yours') : t('companyResearch.stepStatus.none')}</span>
        </span>
      </li>
    </ol>
  );
}

function Issues({ data }: { data: ResearchDelivery }) {
  const { t } = useTranslation();
  const errors = data.errors ?? [];
  const gaps = data.gaps ?? [];
  if (!errors.length && !gaps.length) {
    return <p className="flex items-center gap-2 text-sm text-(--color-success)"><Check className="size-4" aria-hidden />{t('companyResearch.noIssues')}</p>;
  }
  return (
    <ul className="space-y-1.5 text-sm">
      {errors.map(error => (
        <li key={error} role="alert" className="flex gap-2 text-(--color-loss)"><CircleAlert className="mt-0.5 size-4 shrink-0" aria-hidden />{describeIssue(t, error)}</li>
      ))}
      {gaps.map(gap => (
        <li key={gap} className="flex gap-2 text-(--color-text-secondary)"><AlertTriangle className="mt-0.5 size-4 shrink-0 text-(--color-warning)" aria-hidden />{describeIssue(t, gap)}</li>
      ))}
    </ul>
  );
}

const PEER_COLUMNS = ['revenue', 'revenue_growth', 'gross_margin', 'operating_margin', 'net_margin', 'free_cashflow', 'roe', 'debt_ratio'] as const;

function multiple(value: number | null | undefined) {
  return value === null || value === undefined ? '—' : `${value.toFixed(1)}x`;
}

const FUNDAMENTAL_KEYS = ['gross_margin', 'operating_margin', 'net_margin', 'efficiency_ratio', 'roe', 'roa', 'loan_to_deposit', 'provision_ratio', 'loss_ratio', 'net_debt'] as const;

/** The latest fiscal year's measures for this kind of company, as the filings give them. */
function Fundamentals({ fundamentals }: { fundamentals: ResearchFundamentals }) {
  const { t } = useTranslation();
  const locale = useLocale();
  const items = FUNDAMENTAL_KEYS.flatMap((key) => {
    const value = fundamentals[key];
    if (value === undefined || value === null) return [];
    const shown = key === 'net_debt' ? compactNumber(value, locale) : percent1(value, locale);
    return [[key, t(`companyResearch.fundamentals.${key}`), shown] as const];
  });
  if (!items.length) return null;
  return (
    <div className="grid grid-cols-2 gap-2 @xl:grid-cols-4" data-testid="research-fundamentals" aria-label={t('companyResearch.fundamentals.title', { period: fundamentals.period })}>
      {items.map(([key, label, value]) => (
        <div key={key} className="rounded-lg bg-(--color-bg-subtle) px-3 py-2" title={key === 'net_debt' ? fundamentals.net_debt_basis : undefined}>
          <p className="text-base font-semibold tabular-nums text-(--color-text-primary)">{value}</p>
          <p className="text-xs text-(--color-text-tertiary)">{label} · {t('companyResearch.fundamentals.title', { period: fiscalYear(fundamentals.period) })}</p>
        </div>
      ))}
    </div>
  );
}

function Valuation({ valuation, industry }: { valuation: ResearchValuation; industry?: ResearchIndustry }) {
  const { t } = useTranslation();
  const locale = useLocale();
  if (!valuation.price_date) return null;
  // Free cash flow says little about a bank's, lender's or broker's cash generation.
  const showFcf = !industry || industry === 'general' || industry === 'insurance';
  const items: [string, string][] = [
    [t('companyResearch.valuation.marketCap', { date: valuation.price_date }), compactNumber(valuation.market_cap ?? 0, locale)],
    [t('companyResearch.valuation.pe'), multiple(valuation.pe)],
    [t('companyResearch.valuation.ps'), multiple(valuation.ps)],
    ...(showFcf ? [[t('companyResearch.valuation.fcfYield'), valuation.fcf_yield === null || valuation.fcf_yield === undefined ? '—' : percent1(valuation.fcf_yield, locale)] as [string, string]] : []),
    ...(valuation.ev_ebitda === null || valuation.ev_ebitda === undefined ? [] : [[t('companyResearch.valuation.evEbitda'), multiple(valuation.ev_ebitda)] as [string, string]]),
  ];
  return (
    <div className="grid grid-cols-2 gap-2 @xl:grid-cols-4" data-testid="research-valuation">
      {items.map(([label, value]) => (
        <div key={label} className="rounded-lg bg-(--color-bg-subtle) px-3 py-2">
          <p className="text-base font-semibold tabular-nums text-(--color-text-primary)">{value}</p>
          <p className="text-xs text-(--color-text-tertiary)">{label}</p>
        </div>
      ))}
    </div>
  );
}

function Peers({ rows }: { rows: ResearchPeerRow[] }) {
  const { t } = useTranslation();
  const locale = useLocale();
  const cell = (metric: string, n: number | null | undefined) => (n === null || n === undefined ? '—' : RATIOS.has(metric) ? percent(n, locale) : compactNumber(n, locale));
  return (
    <div className="overflow-x-auto" data-testid="research-peer-table">
      <table className="w-full text-xs tabular-nums">
        <thead>
          <tr className="text-(--color-text-tertiary)">
            <th className="py-1.5 pr-3 text-left font-medium">{t('companyResearch.peersTable.company')}</th>
            {PEER_COLUMNS.map(c => <th key={c} className="px-2 py-1.5 text-right font-medium">{t(`companyResearch.metric.${c}`, { defaultValue: c })}</th>)}
            <th className="px-2 py-1.5 text-right font-medium">{t('companyResearch.valuation.pe')}</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(row => (
            <tr key={row.cik} className={cn('border-t border-(--color-border-subtle)', row.primary && 'font-medium text-(--color-text-primary)')}>
              <td className="py-1.5 pr-3 text-left">
                {row.name ?? `CIK ${row.cik}`}
                {row.period && <span className="ml-1 text-(--color-text-quaternary)">{fiscalYear(row.period)}</span>}
              </td>
              {row.missing
                ? <td colSpan={PEER_COLUMNS.length + 1} className="px-2 py-1.5 text-right text-(--color-text-tertiary)">{t('companyResearch.peersTable.missing')}</td>
                : <>
                    {PEER_COLUMNS.map(c => <td key={c} className="px-2 py-1.5 text-right">{cell(c, row.values[c])}</td>)}
                    <td className="px-2 py-1.5 text-right">{multiple(row.pe)}</td>
                  </>}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Comparison({ comparison }: { comparison: ResearchComparison }) {
  const { t } = useTranslation();
  const locale = useLocale();
  const summary = comparison.summary;
  const value = (n: number | null | undefined, metric?: string) => (n === null || n === undefined ? '—' : metric && RATIOS.has(metric) ? percent(n, locale) : compactNumber(n, locale));
  const metricName = (metric: string) => t(`companyResearch.metric.${metric}`, { defaultValue: metric });
  // A quarterly filing changes no annual figure; lead with what is new instead.
  const newPeriods = comparison.changes.filter(c => c.kind === 'new_period');
  const periodLabels = [...new Set(newPeriods.map(c => c.label ?? c.end))].slice(-4);
  const periodMetrics = [...new Set(newPeriods.filter(c => periodLabels.includes(c.label ?? c.end)).map(c => c.metric))];
  const headlineMoved = Object.values(comparison.headline.values ?? {}).some(pair => pair.from !== pair.to)
    || comparison.headline.base_period !== comparison.headline.period;
  return (
    <div className="space-y-4">
      <p className="text-sm text-(--color-text-secondary)">{t('companyResearch.compare.since', { date: comparison.base_as_of ?? '—' })}</p>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {(['new_filings', 'new_periods', 'revisions', 'incomparable'] as const).map(key => (
          <div key={key} className="rounded-lg bg-(--color-bg-subtle) px-3 py-2">
            <p className="text-lg font-semibold tabular-nums text-(--color-text-primary)">{summary[key] ?? 0}</p>
            <p className="text-xs text-(--color-text-tertiary)">{t(`companyResearch.compare.${key}`)}</p>
          </div>
        ))}
      </div>
      {newPeriods.length > 0 && (
        <div className="overflow-x-auto">
          <p className="mb-1 text-xs text-(--color-text-tertiary)">{t('companyResearch.compare.newPeriodsTitle')}</p>
          <table className="w-full text-sm">
            <thead className="text-xs text-(--color-text-tertiary)">
              <tr><th className="py-1 text-left font-normal">{t('companyResearch.compare.metric')}</th>{periodLabels.map(label => <th key={label} className="py-1 text-right font-normal">{label}</th>)}</tr>
            </thead>
            <tbody className="tabular-nums">
              {periodMetrics.map(metric => (
                <tr key={metric} className="border-t border-(--color-border-subtle)">
                  <td className="py-1.5 text-(--color-text-secondary)">{metricName(metric)}</td>
                  {periodLabels.map(label => {
                    const change = newPeriods.find(c => c.metric === metric && (c.label ?? c.end) === label);
                    return <td key={label} className="py-1.5 text-right font-medium">{value(change?.to, metric)}</td>;
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {comparison.headline.values && headlineMoved && (
        <table className="w-full text-sm">
          <thead className="text-xs text-(--color-text-tertiary)">
            <tr><th className="py-1 text-left font-normal">{t('companyResearch.compare.metric')}</th><th className="py-1 text-right font-normal">{t('companyResearch.compare.baseColumn', { period: comparison.headline.base_period ?? '' })}</th><th className="py-1 text-right font-normal">{t('companyResearch.compare.nowColumn', { period: comparison.headline.period ?? '' })}</th></tr>
          </thead>
          <tbody className="tabular-nums">
            {Object.entries(comparison.headline.values).map(([metric, pair]) => (
              <tr key={metric} className="border-t border-(--color-border-subtle)"><td className="py-1.5 text-(--color-text-secondary)">{metricName(metric)}</td><td className="py-1.5 text-right">{value(pair.from, metric)}</td><td className={cn('py-1.5 text-right font-medium', pair.from !== pair.to && 'text-(--color-text-primary)')}>{value(pair.to, metric)}</td></tr>
            ))}
          </tbody>
        </table>
      )}
      {comparison.headline.values && !headlineMoved && <p className="text-xs text-(--color-text-tertiary)">{t('companyResearch.compare.annualUnchanged')}</p>}
      {comparison.changes.length > 0 && (
        <details className="group">
          <summary className="cursor-pointer text-sm text-(--color-text-secondary) hover:text-(--color-text-primary)">{t('companyResearch.compare.details', { count: comparison.changes.length })}</summary>
          <ul className="mt-2 max-h-64 space-y-1 overflow-y-auto text-xs">
            {comparison.changes.map(change => (
              <li key={`${change.kind}-${change.scope}-${change.metric}-${change.end}`} className="flex flex-wrap gap-x-2 text-(--color-text-secondary)">
                <span className="font-medium text-(--color-text-primary)">{t(`companyResearch.compare.kind.${change.kind}`)}</span>
                <span>{change.label ?? change.end} · {metricName(change.metric)}</span>
                <span className="tabular-nums">{change.from !== undefined ? `${value(change.from)} → ` : ''}{change.to !== undefined ? value(change.to) : ''}</span>
                {change.reason && <span className="text-(--color-text-tertiary)">({change.reason})</span>}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

function ReportPdf({ workspaceId, path }: { workspaceId: string; path: string }) {
  const { t } = useTranslation();
  const served = useServedHtml(workspaceId, path, { kind: 'owner' });
  return <DropdownMenuItem disabled={!served.plainUrl} onSelect={() => {
    if (served.plainUrl) void exportServedPdf({ filePath: path, servedUrl: served.plainUrl, openUrl: served.openUrl,
      pageNumbers: true, printHint: t('filePanel.pdfPrintHint'), generatingHint: t('filePanel.pdfGenerating') });
  }}>{t('companyResearch.fullPdf')}</DropdownMenuItem>;
}

function JudgmentCard({ item, decision, busy, onDecide }: { item: JudgmentItem; decision?: Decision; busy: boolean; onDecide: (d: Decision | null) => void }) {
  const { t } = useTranslation();
  const review = item.kind === 'review';
  const changed = review && (item.verdict === 'weaken' || item.verdict === 'mixed') && item.proposed_statement && item.proposed_statement !== item.statement;
  return (
    <li className={cn('rounded-lg border p-3 transition-colors', decision === 'adopted' ? 'border-(--color-success)/50' : decision === 'rejected' ? 'border-(--color-border-subtle) opacity-70' : 'border-(--color-border-default)')}>
      <div className="mb-1.5 flex flex-wrap items-center gap-2 text-xs">
        <span className="font-mono text-(--color-text-tertiary)">{review ? item.base_id : item.id}</span>
        {review && item.verdict && <span className={cn('rounded-full border px-2 py-0.5', VERDICT_TONE[item.verdict])}>{t(`companyResearch.verdict.${item.verdict}`)}</span>}
        {!review && <span className="rounded-full bg-(--color-info-soft) px-2 py-0.5 text-(--color-info)">{t('companyResearch.judgment.new')}</span>}
      </div>
      {changed ? <details className="mt-2 text-sm text-(--color-text-secondary)"><summary className="cursor-pointer">{t('companyResearch.original')}</summary>{item.statement}</details>
        : <p className="text-sm text-(--color-text-primary)">{item.statement}</p>}
      {changed && <p className="mt-1 text-sm text-(--color-text-primary)">{item.proposed_statement}</p>}
      {item.reason && <p className="mt-1.5 text-sm leading-6 text-(--color-text-secondary)">{item.reason}</p>}
      {item.counter && <p className="mt-1.5 text-sm leading-6 text-(--color-text-secondary)">{t('companyResearch.judgment.counter', { text: item.counter.text })}</p>}
      <div className="mt-2.5 flex items-center gap-2">
        <Button size="sm" variant={decision === 'adopted' ? 'default' : 'outline'} className="min-h-9 gap-1 px-2.5 text-xs" disabled={busy || (review && !item.sources.length)} aria-pressed={decision === 'adopted'} onClick={() => onDecide(decision === 'adopted' ? null : 'adopted')}>
          <Check className="size-3" aria-hidden />{t('companyResearch.judgment.adopt')}
        </Button>
        <Button size="sm" variant={decision === 'rejected' ? 'secondary' : 'ghost'} className="min-h-9 gap-1 px-2.5 text-xs" disabled={busy} aria-pressed={decision === 'rejected'} onClick={() => onDecide(decision === 'rejected' ? null : 'rejected')}>
          <X className="size-3" aria-hidden />{t(review ? 'companyResearch.judgment.keepOld' : 'companyResearch.judgment.reject')}
        </Button>
      </div>
    </li>
  );
}

function Judgments({ threadId, judgments }: { threadId: string; judgments: ResearchJudgments }) {
  const { t } = useTranslation();
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: (decisions: Record<string, Decision | null>) => decideJudgments(threadId, decisions),
    onSuccess: updated => {
      void client.invalidateQueries({ queryKey: queryKeys.companyResearch.timeline(threadId) });
      client.setQueryData<ResearchDelivery | null>(queryKeys.companyResearch.detail(threadId), old => old && old.judgments
        ? { ...old, judgments: { ...old.judgments, decisions: updated.decisions, confirmed: updated.confirmed } }
        : old);
    },
  });
  const undecided = judgments.items.filter(item => !judgments.decisions[item.id]);
  const eligible = undecided.filter(item => item.kind === 'new' || item.sources.length);

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-(--color-text-secondary)">{undecided.length ? t('companyResearch.judgment.pending', { count: undecided.length }) : t('companyResearch.judgment.allDecided', { count: judgments.confirmed.length })}</p>
        {mutation.isError && <p role="alert">{t('companyResearch.decisionError')}</p>}
        {eligible.length < undecided.length && <span className="text-xs">{t('companyResearch.skipped', { count: undecided.length - eligible.length })}</span>}
        {eligible.length > 0 && undecided.length > 1 && (
          <Button size="sm" variant="outline" className="h-7 text-xs" disabled={mutation.isPending} onClick={() => mutation.mutate(Object.fromEntries(eligible.map(item => [item.id, 'adopted' as const])))}>
            {t('companyResearch.judgment.adoptAll')}
          </Button>
        )}
      </div>
      <ul className="space-y-2">
        {judgments.items.map(item => (
          <JudgmentCard key={item.id} item={item} decision={judgments.decisions[item.id]} busy={mutation.isPending} onDecide={decision => mutation.mutate({ [item.id]: decision })} />
        ))}
      </ul>
      {mutation.isError && <p role="alert" className="text-xs text-(--color-loss)">{t('companyResearch.judgment.saveError')}</p>}
      <JudgmentHistory threadId={threadId} />
    </div>
  );
}

/** How each judgment fared across this company's versions: proposed, then every review's verdict. */
function JudgmentHistory({ threadId }: { threadId: string }) {
  const { t } = useTranslation();
  const timeline = useQuery({ queryKey: queryKeys.companyResearch.timeline(threadId), queryFn: () => getJudgmentTimeline(threadId), staleTime: 60_000, retry: false });
  // Only judgments that have been reviewed at least once have a history worth showing.
  const lines = (timeline.data?.judgments ?? []).filter((line: JudgmentLine) => line.events.some(e => e.kind === 'review'));
  const locale = useLocale();
  if (!lines.length) return null;
  const stats = timeline.data?.stats;
  return (
    <section aria-label={t('companyResearch.judgment.history')} className="space-y-2 border-t border-(--color-border-subtle) pt-3">
      <h4 className="text-xs font-medium text-(--color-text-secondary)">{t('companyResearch.judgment.history')}</h4>
      {stats && (
        <p className="text-xs text-(--color-text-tertiary)" data-testid="judgment-backtest" title={stats.note}>
          {stats.total.decided
            ? t('companyResearch.judgment.backtest', {
              rate: percent1(stats.total.support_rate ?? 0, locale), decided: stats.total.decided,
              support: stats.total.support, weaken: stats.total.weaken, mixed: stats.total.mixed,
              insufficient: stats.total.insufficient, never: stats.never_reviewed,
            })
            : t('companyResearch.judgment.backtestEmpty')}
        </p>
      )}
      <ul className="space-y-2">
        {lines.map(line => (
          <li key={line.id} className="rounded-md border border-(--color-border-subtle) p-2 text-xs">
            <p className="text-(--color-text-primary)">{line.statement}</p>
            <ol className="mt-1.5 flex flex-wrap items-center gap-1.5">
              {line.events.map((event, i) => (
                <li key={`${event.thread_id}-${i}`} className="flex items-center gap-1">
                  {i > 0 && <span aria-hidden className="text-(--color-text-quaternary)">→</span>}
                  <span className="text-(--color-text-tertiary)">{event.as_of ?? ''}</span>
                  {event.kind === 'proposed'
                    ? <span className="rounded-full border px-1.5 py-0.5">{t('companyResearch.judgment.proposed')}</span>
                    : event.verdict && <span className={cn('rounded-full border px-1.5 py-0.5', VERDICT_TONE[event.verdict])} title={event.reason ?? undefined}>{t(`companyResearch.verdict.${event.verdict}`)}</span>}
                  {event.decision && <span className="text-(--color-text-tertiary)">({t(`companyResearch.judgment.decided.${event.decision}`)})</span>}
                </li>
              ))}
            </ol>
          </li>
        ))}
      </ul>
    </section>
  );
}

function Files({ data, onDownload }: { data: ResearchDelivery; onDownload: (name: string) => void }) {
  const files = [...(data.files ?? [])].filter(name => !name.endsWith('.lock')).sort((a, b) => {
    const ia = FILE_ORDER.indexOf(a); const ib = FILE_ORDER.indexOf(b);
    return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib) || a.localeCompare(b);
  });
  // The investment memo (memo/memo.docx or .pdf) leads the list when there is one.
  files.unshift(...(data.memos ?? []));
  return (
    <ul className="grid gap-1 sm:grid-cols-2">
      {files.map(name => (
        <li key={name}>
          <button type="button" className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm text-(--color-text-secondary) hover:bg-(--color-bg-hover) hover:text-(--color-text-primary)" onClick={() => onDownload(name)}>
            <FileText className="size-3.5 shrink-0" aria-hidden /><span className="truncate">{name}</span><Download className="ml-auto size-3.5 shrink-0 opacity-60" aria-hidden />
          </button>
        </li>
      ))}
    </ul>
  );
}

function VersionMenu({ threadId, current }: { threadId: string; current?: number }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const versions = useQuery({ queryKey: queryKeys.companyResearch.versions(threadId), queryFn: () => getResearchVersions(threadId), staleTime: 60_000, retry: false });
  // A failed or abandoned run is not a version; the thread on screen always is.
  const list = (versions.data ?? []).filter(v => v.thread_id === threadId || v.status === 'delivered' || v.status === 'running' || v.status === undefined);
  if (list.length < 2) return <span className="rounded-full bg-(--color-bg-tag) px-2 py-0.5 text-xs text-(--color-text-secondary)">v{current ?? 1}</span>;
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button type="button" className="inline-flex min-h-9 items-center gap-1 rounded-full bg-(--color-bg-tag) px-2 py-0.5 text-xs text-(--color-text-secondary) hover:text-(--color-text-primary)">
          <History className="size-3" aria-hidden />v{current ?? 1}<ChevronDown className="size-3" aria-hidden />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start">
        <DropdownMenuLabel>{t('companyResearch.versions')}</DropdownMenuLabel>
        {list.map(v => (
          <DropdownMenuItem key={v.thread_id} disabled={v.thread_id === threadId} onSelect={() => navigate(`/chat/t/${v.thread_id}`)}>
            v{v.version} · {v.start ? t('companyResearch.rangeText', { start: v.start, end: v.as_of }) : v.as_of}{v.status === 'running' ? ` · ${t('companyResearch.running')}` : ''}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function useSectionLabel() {
  const { t } = useTranslation();
  return (key: string) => {
    if (/^J\d+$/.test(key)) return key;
    const part = key.replace(' (revised)', '').replace(/\d+$/, '');
    const label = t(`companyResearch.quality.part.${part}`, { defaultValue: key });
    return part === 'reviews' ? label + ' ' + key.slice(part.length) : label;
  };
}

function Quality({ quality, run }: { quality: ResearchQuality; run?: ResearchRunLedger | null }) {
  const { t } = useTranslation();
  const rate = (value?: number | null) => (value === null || value === undefined ? '—' : `${Math.round(value * 1000) / 10}%`);
  const section = useSectionLabel();
  const tiles: [string, string][] = [
    ['numbers', quality.numbers.checked ? `${quality.numbers.matched ?? 0}/${quality.numbers.checked}` : '—'],
    ['coverage', rate(quality.coverage_rate)],
    ['support', rate(quality.support_rate)],
    ['firstIssues', quality.first_issues === null || quality.first_issues === undefined ? '—' : String(quality.first_issues)],
  ];
  const notes = [...quality.removed.map(n => ({ ...n, kind: 'removed' })), ...quality.dropped.map(n => ({ ...n, kind: 'dropped' }))];
  return (
    <div className="space-y-3 text-sm" data-testid="research-quality">
      {quality.schedule?.map(row => <p key={row.section}>{section(row.section)} · {row.role} · {row.reason}</p>)}
      <div className="grid grid-cols-2 gap-2 @md:grid-cols-4">
        {tiles.map(([key, value]) => (
          <div key={key} className="rounded-md border border-(--color-border-subtle) px-3 py-2">
            <p className="text-xs text-(--color-text-tertiary)">{t(`companyResearch.quality.${key}`)}</p>
            <p className="text-base font-semibold tabular-nums text-(--color-text-primary)">{value}</p>
          </div>
        ))}
      </div>
      {quality.revised.length > 0 && <p className="text-(--color-text-secondary)">{t('companyResearch.quality.revised', { parts: quality.revised.map(section).join('、') })}</p>}
      {quality.unchecked.length > 0 && <p className="text-(--color-warning)">{t('companyResearch.quality.unchecked', { parts: quality.unchecked.map(section).join('、') })}</p>}
      {Object.entries(quality.uncovered).map(([key, missing]) => (
        <p key={key} className="text-(--color-warning)">{t('companyResearch.quality.uncovered', { part: section(key), items: missing.map(m => m.replace('没有覆盖：', '')).join('；') })}</p>
      ))}
      {quality.judgment_conflicts.map(conflict => (
        <p key={conflict.id} className="text-(--color-warning)">{t('companyResearch.quality.conflict', { id: conflict.id, reason: conflict.reason })}</p>
      ))}
      {notes.length > 0 && (
        <ul className="space-y-1">
          {notes.map((note, i) => (
            <li key={i} className="text-(--color-text-secondary)">
              <span className="mr-1 rounded bg-(--color-bg-tag) px-1.5 py-0.5 text-xs">{t(`companyResearch.quality.${note.kind}`)}</span>
              {section(note.section)}：{note.text}<span className="text-(--color-text-tertiary)">（{note.reason}）</span>
            </li>
          ))}
        </ul>
      )}
      {run && <RunLedger run={run} />}
    </div>
  );
}

/** The same run's time, model calls and cost, beside its quality numbers. */
function RunLedger({ run }: { run: ResearchRunLedger }) {
  const { t } = useTranslation();
  const money = (usd: number | null) => (usd === null ? '—' : `$${usd >= 0.01 ? usd.toFixed(2) : usd.toPrecision(2)}`);
  const secs = (s: number | null) => (s === null ? '—' : `${Math.round(s)} s`);
  return (
    <section aria-label={t('companyResearch.run.title')} className="space-y-1.5 border-t border-(--color-border-subtle) pt-3">
      <h4 className="text-xs font-medium text-(--color-text-secondary)">{t('companyResearch.run.title')}</h4>
      <p className="text-(--color-text-secondary)">
        {t('companyResearch.run.summary', { seconds: secs(run.duration_s), agents: run.agents ?? 0, calls: run.calls ?? 0, cost: money(run.cost_usd) })}
        {run.cache_rate !== null && <span className="text-(--color-text-tertiary)">{' '}{t('companyResearch.run.cache', { rate: `${Math.round(run.cache_rate * 100)}%` })}</span>}
      </p>
      {run.phases.length > 0 && (
        <ul className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-(--color-text-tertiary)">
          {run.phases.map(row => (
            <li key={row.phase}>{row.phase}：{secs(row.seconds)} · {t('companyResearch.run.calls', { count: row.calls ?? 0 })} · {money(row.cost_usd)}</li>
          ))}
        </ul>
      )}
    </section>
  );
}

function TabButton({ active, onClick, children }: { active: boolean; onClick: () => void; children: ReactNode }) {
  return (
    <button type="button" role="tab" aria-selected={active} onClick={onClick}
      className={cn('min-h-10 border-b-2 px-2 py-2 text-sm whitespace-nowrap transition-colors focus-visible:outline-2 focus-visible:-outline-offset-2', active ? 'border-(--color-text-primary) font-medium text-(--color-text-primary)' : 'border-transparent text-(--color-text-secondary) hover:bg-(--color-bg-hover) hover:text-(--color-text-primary)')}>
      {children}
    </button>
  );
}

export default function CompanyResearchResult({ threadId, workspaceId, onOpenFile, onReport, onResume, onMemo, onLoadTurn }: { /** Set while the turn that started the research is paged out. */ onLoadTurn?: () => void; threadId: string; workspaceId: string; onOpenFile?: (path: string) => void; onReport?: (message: string) => void; onResume?: (message: string) => void; onMemo?: (message: string, format: 'docx' | 'pdf') => void }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const sectionLabel = useSectionLabel();
  const repair = useMutation({
    mutationFn: (data: ResearchDelivery) => createThreadWithTitle({
      workspaceId, companyResearchRepair: threadId, firstQuery: '',
      companyResearch: { ...data.spec, focus: data.spec.focus ?? '' },
      title: `${data.company ?? data.spec.cik} · ${data.spec.as_of} · ${t('companyResearch.repair')}`,
    }),
    onSuccess: thread => navigate(`/chat/t/${thread.thread_id}`, { state: { workspaceId, skills: ['company-research'], initialMessage: t('companyResearch.repair') } }),
  });
  const [feedback, setFeedback] = useState<{ threadId: string; status: 'checking' | 'done' | 'error' } | null>(null);
  const [tab, setTab] = useState<Tab>('overview');
  const [reviewing, setReviewing] = useState(false);
  // The failed run a resume was sent for, so the button is not pressed twice for it.
  const [resumeSent, setResumeSent] = useState<string | null>(null);
  const [updates, setUpdates] = useState<{ status: 'checking' | 'error' } | ResearchUpdates | null>(null);
  const checkUpdates = async () => {
    setUpdates({ status: 'checking' });
    try { setUpdates(await getResearchUpdates(threadId)); } catch { setUpdates({ status: 'error' }); }
  };
  const [alertDismissed, setAlertDismissed] = useState(false);
  const { preferences } = usePreferences();
  const updatePreferences = useUpdatePreferences();
  const watching = (preferences?.other_preference as Record<string, unknown> | undefined)?.filing_watch !== false;
  // The recheck asks for a fresh deep check; other loads may reuse the server's.
  const freshNext = useRef(false);
  const query = useQuery({
    queryKey: queryKeys.companyResearch.detail(threadId),
    queryFn: () => { const fresh = freshNext.current; freshNext.current = false; return getResearchDelivery(threadId, fresh); },
    enabled: Boolean(threadId && threadId !== '__default__'),
    refetchInterval: q => (q.state.data?.state === 'pending' || q.state.data?.state === 'running') ? 10000 : false,
    retry: false,
  });
  const data = query.data;
  const status = feedback?.threadId === threadId ? feedback.status : null;
  const recheck = async () => {
    setFeedback({ threadId, status: 'checking' });
    freshNext.current = true;
    const result = await query.refetch();
    setFeedback({ threadId, status: result.isError || !result.data ? 'error' : 'done' });
  };
  const recheckButton = (
    <Button size="sm" variant="outline" className="h-8 gap-1.5 text-xs" disabled={query.isFetching || status === 'checking'} onClick={() => { void recheck(); }}>
      <RefreshCw className={cn('size-3.5', status === 'checking' && 'animate-spin')} aria-hidden />
      {t(status === 'checking' ? 'companyResearch.checking' : 'companyResearch.refresh')}
    </Button>
  );
  if (!data) {
    return query.isError
      ? <section className="my-4 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-(--color-border-default) bg-(--color-bg-card) p-4"><p role="alert" className="text-sm text-(--color-loss)">{t('companyResearch.checkError')}</p>{recheckButton}</section>
      : null;
  }

  // The daily filing watch's alert stands in until the user checks again or dismisses it.
  const alert = data.alerts && !alertDismissed ? { cik: data.spec.cik, as_of: data.spec.as_of, checked_at: data.alerts.checked_at, filings: data.alerts.filings, suggested_as_of: data.alerts.suggested_as_of } : null;
  const shown = updates ?? alert;
  const found = shown && 'filings' in shown ? shown : null;
  const dismissAlert = () => { setAlertDismissed(true); void dismissResearchAlert(threadId).catch(() => {}); };
  const files = data.files ?? [];
  const has = (name: string) => files.includes(name);
  const download = (name: string) => { void triggerFileDownload(workspaceId, `${data.root}/${name}`); };
  const openReport = () => (onOpenFile ? onOpenFile(`${data.root}/report.html`) : download('report.html'));
  const delivered = data.state === 'partial' && (!data.progress || data.progress.status === 'completed');
  const pending = data.quality?.pending ?? [];
  const tabs: Tab[] = ['overview'];
  if (data.quality) tabs.push('quality');
  if (data.peers?.companies.length) tabs.push('peers');
  if (data.comparison) tabs.push('changes');
  if (delivered && data.judgments?.items.length) tabs.push('judgments');
  if (delivered && (files.length || data.memos?.length)) tabs.push('files');
  const activeTab = tabs.includes(tab) ? tab : 'overview';

  const failed = data.state === 'failed' || data.progress?.status === 'failed' || data.progress?.status === 'interrupted';
  const title = data.company ?? `CIK ${data.spec.cik}`;

  return (
    <section className="@container my-4 overflow-hidden rounded-xl border border-(--color-border-default) bg-(--color-bg-card)" aria-label={t('companyResearch.title')}>
      <header className="flex flex-wrap items-start justify-between gap-3 border-b border-(--color-border-subtle) px-4 py-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="min-w-0 text-base font-semibold wrap-anywhere text-(--color-text-primary)">{title}</h3>
            <VersionMenu threadId={threadId} current={data.version} />
            <span className={cn('rounded-full px-2 py-0.5 text-xs font-medium', STATE_TONE[data.state])} data-testid="research-state">{pending.length && delivered ? t('companyResearch.partialLabel') : t(`companyResearch.${data.state}`)}</span>
          </div>
          <p className="mt-0.5 text-xs text-(--color-text-tertiary)">
            {data.spec.start
              ? t('companyResearch.range', { start: data.spec.start, end: data.spec.as_of })
              : t('companyResearch.asOf', { date: data.spec.as_of })} · CIK {data.spec.cik}
            {data.base_thread_id && data.comparison?.base_as_of ? ` · ${t('companyResearch.baseDate', { date: data.comparison.base_as_of })}` : ''}
          </p>
          {onLoadTurn && (
            <button type="button" onClick={onLoadTurn} className="tap-target mt-0.5 rounded text-xs text-(--color-text-tertiary) underline-offset-2 hover:text-(--color-text-secondary) hover:underline">
              {t('companyResearch.loadItsTurn')}
            </button>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {delivered && has('report.html') && (
            <Button size="sm" className="min-h-9 gap-1.5 text-sm" onClick={openReport}><FileText className="size-3.5" aria-hidden />{t('companyResearch.openReport')}</Button>
          )}
          {delivered && has('research.xlsx') && (
            <Button size="sm" variant="outline" className="min-h-9 gap-1.5 text-sm" onClick={() => download('research.xlsx')}><Download className="size-3.5" aria-hidden />{t('companyResearch.downloadExcel')}</Button>
          )}
          {delivered && <Button size="sm" variant="outline" className="min-h-9 text-sm" onClick={() => setReviewing(true)}>{t('companyResearch.startReview')}</Button>}
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button type="button" className="tap-target inline-flex min-h-9 gap-1 px-2 text-sm items-center justify-center rounded-md text-(--color-text-secondary) hover:bg-(--color-bg-hover) hover:text-(--color-text-primary) focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring" aria-label={t('companyResearch.more')}>{delivered && t('companyResearch.export')}<MoreHorizontal className="size-4" aria-hidden /></button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem disabled={query.isFetching} onSelect={() => { void recheck(); }}><RefreshCw className="size-3.5" aria-hidden />{t('companyResearch.refresh')}</DropdownMenuItem>
              {delivered && onReport && <DropdownMenuItem onSelect={() => onReport(t('companyResearch.reportOnly'))}>{t('companyResearch.reportOnly')}</DropdownMenuItem>}
              {delivered && <DropdownMenuSeparator />}
              {delivered && <DropdownMenuItem onSelect={() => { void checkUpdates(); }}><Bell className="size-3.5" aria-hidden />{t('companyResearch.updates.check')}</DropdownMenuItem>}
              {delivered && (
                <DropdownMenuCheckboxItem checked={watching} onCheckedChange={on => { void updatePreferences.mutateAsync({ other_preference: { filing_watch: on ? null : false } }); }}>
                  {t('companyResearch.updates.watch')}
                </DropdownMenuCheckboxItem>
              )}
              {delivered && has('report.html') && <ReportPdf workspaceId={workspaceId} path={`${data.root}/report.html`} />}
              {delivered && onMemo && <DropdownMenuSeparator />}
              {delivered && onMemo && (['docx', 'pdf'] as const).map(format => (
                <DropdownMenuItem key={format} onSelect={() => { onMemo(t('companyResearch.memo.message', { format: format === 'docx' ? 'Word' : 'PDF' }), format); }}>
                  <FileSignature className="size-3.5" aria-hidden />{t(format === 'docx' ? 'companyResearch.memo.word' : 'companyResearch.memo.pdf')}
                </DropdownMenuItem>
              ))}
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </header>

      <div className="space-y-4 px-4 py-3">
        {delivered && data.highlight && <p className="text-sm leading-6 text-(--color-text-primary)">{data.highlight}</p>}
        {delivered && pending.length > 0 && <button className="w-full rounded-md bg-(--color-warning-soft) p-3 text-left text-sm text-(--color-warning)" onClick={() => setTab('quality')}>
          {t('companyResearch.partialReview')} · {pending.map(sectionLabel).join('、')}
        </button>}
        <div aria-hidden className="flex gap-1">
          {(data.spec.peers?.length ? PEER_STEPS : STEPS).map(name => <span key={name} className={cn('size-1.5', data.progress?.steps?.[name]?.status === 'done' ? 'bg-(--color-success)' : 'bg-(--color-border-default)')} />)}
        </div>
        {delivered && pending.length > 0 && <Button variant="outline" disabled={repair.isPending} onClick={() => repair.mutate(data)}>{t('companyResearch.repair')}</Button>}
        {repair.isError && <p role="alert">{repair.error.message}</p>}
        <Stepper data={data} />
        {data.progress?.status === 'running' && data.progress.activity && <p role="status" className="text-xs text-(--color-text-secondary)">
          {t('companyResearch.finishedCalls', { count: data.progress.activity.finished })} · {data.progress.activity.roles.join(' / ') || t('companyResearch.checking')}
        </p>}
        {shown && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-(--color-border-subtle) bg-(--color-bg-subtle) px-3 py-2 text-sm text-(--color-text-secondary)" role="status" data-testid="research-updates">
            <span>
              {!updates && alert ? `${t('companyResearch.updates.alert')} ` : ''}
              {'status' in shown
                ? (shown.status === 'checking' ? t('companyResearch.updates.checking') : t('companyResearch.updates.error'))
                : shown.filings.length
                  ? t('companyResearch.updates.found', {
                      count: shown.filings.length,
                      list: shown.filings.map(f => `${f.form} ${f.report_date ?? ''}（${f.accepted_date}）`).join('、'),
                    })
                  : t('companyResearch.updates.none', { date: data.spec.as_of })}
            </span>
            {found && found.filings.length > 0 && (
              <Button size="sm" variant="outline" className="h-7 gap-1.5 text-xs" onClick={() => setReviewing(true)}>
                <GitCompareArrows className="size-3.5" aria-hidden />{t('companyResearch.updates.review', { date: found.suggested_as_of })}
              </Button>
            )}
            {!updates && alert && (
              <Button size="sm" variant="ghost" className="h-7 text-xs" onClick={dismissAlert}>{t('companyResearch.updates.dismiss')}</Button>
            )}
          </div>
        )}
        {failed && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-(--color-loss-soft) px-3 py-2 text-sm text-(--color-loss)" role="alert">
            <span>{t(onResume ? 'companyResearch.failedResumeHint' : 'companyResearch.failedHint', { step: data.progress?.current ? t(`companyResearch.step.${data.progress.current}`, { defaultValue: data.progress.current }) : '—' })}</span>
            {onResume && (
              <Button size="sm" variant="outline" className="h-7 gap-1.5 text-xs" disabled={resumeSent === data.progress?.run_id} onClick={() => { setResumeSent(data.progress?.run_id ?? ''); onResume(t('companyResearch.resumeMessage')); }}>
                <RefreshCw className="size-3.5" aria-hidden />{t('companyResearch.resume')}
              </Button>
            )}
          </div>
        )}
        {tabs.length > 1 && (
          <div role="tablist" className="flex flex-wrap gap-x-3 gap-y-1 border-b border-(--color-border-subtle)">
            {tabs.map(name => (
              <TabButton key={name} active={activeTab === name} onClick={() => setTab(name)}>
                {t(`companyResearch.tab.${name}`)}
                {name === 'judgments' && data.judgments && data.judgments.items.some(i => !data.judgments!.decisions[i.id]) && <span className="ml-1 inline-block size-1.5 rounded-full bg-(--color-warning) align-middle" aria-hidden />}
              </TabButton>
            ))}
          </div>
        )}
        <div role="tabpanel">
          {activeTab === 'overview' && delivered && data.valuation?.price_date && <div className="mb-3"><Valuation valuation={data.valuation} industry={data.industry} /></div>}
          {activeTab === 'overview' && delivered && data.fundamentals && <div className="mb-3"><Fundamentals fundamentals={data.fundamentals} /></div>}
          {activeTab === 'quality' && data.quality && <Quality quality={data.quality} run={data.run} />}
          {activeTab === 'peers' && data.peers && <Peers rows={data.peers.companies} />}
          {activeTab === 'overview' && (delivered || data.state === 'invalid' || data.state === 'blocked' ? <Issues data={data} /> : data.state === 'running' || data.state === 'pending'
            ? <p className="flex items-center gap-2 text-sm text-(--color-text-secondary)"><Loader2 className="size-4 animate-spin" aria-hidden />{t('companyResearch.runningHint')}</p>
            : null)}
          {activeTab === 'changes' && data.comparison && <Comparison comparison={data.comparison} />}
          {activeTab === 'judgments' && data.judgments && <Judgments threadId={threadId} judgments={data.judgments} />}
          {activeTab === 'files' && <Files data={data} onDownload={download} />}
        </div>
        <div className="flex items-center justify-between gap-2">
          <p role="status" aria-live="polite" className="text-xs text-(--color-text-tertiary)">
            {status === 'done' ? t('companyResearch.checked') : status === 'error' ? t('companyResearch.checkError') : ''}
            {query.isError && status !== 'error' ? t('companyResearch.checkError') : ''}
          </p>
          {(failed || data.state === 'invalid' || data.state === 'blocked') && recheckButton}
          {delivered && !PRIMARY_FILES.every(has) && recheckButton}
        </div>
      </div>
      <Dialog open={reviewing} onOpenChange={setReviewing}>
        {reviewing && (
          <CompanyResearchDialog
            workspaceId={workspaceId}
            onOpenChange={setReviewing}
            base={{ threadId, asOf: data.spec.as_of, start: data.spec.start ?? null, peers: data.spec.peers ?? [], focus: data.spec.focus ?? '', suggestedAsOf: found?.suggested_as_of ?? null, company: { cik: data.spec.cik, name: title, ticker: '' } }}
          />
        )}
      </Dialog>
    </section>
  );
}
