import { api } from '@/api/client';

/** `filer` is 'foreign' for a 20-F/40-F filer, which the research cannot read. */
export interface ResearchCompany { cik: string; name: string; ticker: string; filer?: 'foreign' | 'domestic' }

export async function resolveResearchCompany(symbol: string, identity: string) {
  const { data } = await api.post<{ candidates: ResearchCompany[] }>('/api/v1/company-research/resolve', { symbol, identity });
  return data.candidates;
}

export type ResearchState = 'pending' | 'running' | 'failed' | 'partial' | 'blocked' | 'invalid';
export type ResearchStepName = 'collect' | 'peers' | 'prepare' | 'analysis' | 'finalize';

export interface ResearchStep { status: 'waiting' | 'running' | 'done' | 'failed' | 'skipped'; duration_s?: number }

export interface ResearchProgress {
  activity?: { roles: string[]; finished: number };
  status: 'running' | 'completed' | 'failed' | 'interrupted' | string;
  run_id?: string;
  current?: string | null;
  error?: string | null;
  started_at?: number;
  ended_at?: number | null;
  steps?: Partial<Record<ResearchStepName, ResearchStep>>;
}

export type Verdict = 'support' | 'weaken' | 'mixed' | 'insufficient';
export type Decision = 'adopted' | 'rejected';

export interface JudgmentItem {
  id: string;
  kind: 'new' | 'review';
  statement: string;
  sources: string[];
  base_id?: string;
  verdict?: Verdict;
  reason?: string;
  proposed_statement?: string;
  /** The evidence against a conclusion the verifier disputed. */
  counter?: { text: string; sources: string[] };
}

export interface ConfirmedJudgment { id: string; statement: string; sources: string[]; verdict?: Verdict }

export interface ResearchJudgments {
  items: JudgmentItem[];
  base_judgments: ConfirmedJudgment[];
  decisions: Record<string, Decision>;
  confirmed: ConfirmedJudgment[];
}

export interface ResearchChange {
  kind: 'revision' | 'new_period' | 'incomparable';
  scope: 'annual' | 'quarterly';
  metric: string;
  end: string;
  label?: string;
  from?: number | null;
  to?: number | null;
  reason?: string;
}

export interface ResearchComparison {
  base_as_of: string | null;
  summary: { new_filings?: number; revisions?: number; new_periods?: number; incomparable?: number };
  new_filings: { id: string; form?: string; report_date?: string; accepted?: string; url?: string }[];
  headline: { base_period?: string | null; period?: string | null; values?: Record<string, { from: number | null; to: number | null }> };
  changes: ResearchChange[];
}

export interface ResearchPeerRow {
  cik: string;
  name?: string | null;
  primary: boolean;
  missing: boolean;
  period?: string | null;
  values: Partial<Record<'revenue' | 'revenue_growth' | 'gross_margin' | 'operating_margin' | 'net_margin' | 'free_cashflow' | 'roe' | 'debt_ratio', number | null>>;
  pe?: number | null;
  ps?: number | null;
}

export type ResearchIndustry = 'general' | 'bank' | 'lender' | 'broker' | 'insurance';

/** The latest fiscal year's measures, by kind of company; absent when the filings do not give them. */
export interface ResearchFundamentals {
  period: string;
  gross_margin?: number;
  operating_margin?: number;
  net_margin?: number;
  net_debt?: number;
  net_debt_basis?: string;
  efficiency_ratio?: number;
  roe?: number;
  roa?: number;
  loan_to_deposit?: number;
  provision_ratio?: number;
  loss_ratio?: number;
}

export interface ResearchValuation {
  ticker?: string | null;
  price_date?: string;
  price?: number;
  market_cap?: number;
  pe?: number | null;
  ps?: number | null;
  fcf_yield?: number | null;
  ev_ebitda?: number | null;
  reason?: string | null;
}

export interface ResearchDelivery {
  highlight?: string | null;
  state: ResearchState;
  root: string;
  spec: { cik: string; as_of: string; start?: string | null; focus?: string; peers?: string[] };
  company?: string | null;
  gaps?: string[];
  errors?: string[];
  files?: string[];
  /** The investment memo, when written: memo/memo.docx or memo/memo.pdf. */
  memos?: string[];
  /** New 10-K / 10-Q filings the daily filing watch found since the cutoff, until dismissed. */
  alerts?: { filings: ResearchUpdates['filings']; new: string[]; suggested_as_of: string | null; checked_at: string } | null;
  progress?: ResearchProgress | null;
  judgments?: ResearchJudgments | null;
  comparison?: ResearchComparison | null;
  peers?: { companies: ResearchPeerRow[] } | null;
  valuation?: ResearchValuation | null;
  industry?: ResearchIndustry;
  fundamentals?: ResearchFundamentals | null;
  quality?: ResearchQuality | null;
  /** The run ledger: how long the research took, how many model calls, what it cost. */
  run?: ResearchRunLedger | null;
  version?: number;
  base_thread_id?: string | null;
  deep_checked?: boolean;
}

export interface ResearchRunLedger {
  duration_s: number | null;
  agents: number | null;
  calls: number | null;
  cost_usd: number | null;
  cache_rate: number | null;
  phases: { phase: string; seconds: number | null; agents: number | null; calls: number | null; cost_usd: number | null }[];
  slowest: { label: string | null; agent_type: string | null; seconds: number | null; calls: number | null; cost_usd: number | null }[];
}

export interface ResearchQualityNote {
  section: string;
  text: string;
  reason: string;
}

export interface ResearchQuality {
  pending?: string[] | null;
  verdicts?: Record<string, number>;
  schedule?: { section: string; role: string; reason?: string }[];
  claims?: number | null;
  numbers: { checked?: number; matched?: number };
  number_rate?: number | null;
  coverage_rate?: number | null;
  support_rate?: number | null;
  first_issues?: number | null;
  revised: string[];
  removed: ResearchQualityNote[];
  dropped: ResearchQualityNote[];
  judgment_conflicts: { id: string; reason: string }[];
  uncovered: Record<string, string[]>;
  unchecked: string[];
}

export interface ResearchVersion {
  thread_id: string;
  title?: string | null;
  as_of: string | null;
  start?: string | null;
  version: number;
  base_thread_id?: string | null;
  created_at?: string | null;
  status?: 'delivered' | 'running' | 'failed' | 'pending' | 'unknown';
}

function isNotFound(error: unknown) {
  return typeof error === 'object' && error !== null && 'response' in error && (error.response as { status?: number })?.status === 404;
}

export async function getResearchDelivery(threadId: string, fresh = false): Promise<ResearchDelivery | null> {
  try {
    const { data } = await api.get<ResearchDelivery>(`/api/v1/threads/${threadId}/company-research`, fresh ? { params: { fresh: true } } : undefined);
    return data;
  } catch (error) {
    if (isNotFound(error)) return null;
    throw error;
  }
}

export async function getResearchVersions(threadId: string): Promise<ResearchVersion[]> {
  const { data } = await api.get<{ versions: ResearchVersion[] }>(`/api/v1/threads/${threadId}/company-research/versions`);
  return data.versions;
}

export interface ResearchUpdates {
  cik: string;
  as_of: string;
  checked_at: string;
  filings: { accession: string; form: string; report_date?: string | null; accepted: string; accepted_date: string }[];
  suggested_as_of: string | null;
}

/** New 10-K / 10-Q filings since the research's cutoff (earnings update check). */
export async function getResearchUpdates(threadId: string): Promise<ResearchUpdates> {
  const { data } = await api.get<ResearchUpdates>(`/api/v1/threads/${threadId}/company-research/updates`);
  return data;
}

export async function decideJudgments(threadId: string, decisions: Record<string, Decision | null>) {
  const { data } = await api.post<ResearchJudgments>(`/api/v1/threads/${threadId}/company-research/judgments`, { decisions });
  return data;
}

export interface JudgmentEvent {
  thread_id: string;
  as_of: string | null;
  version: number | null;
  kind: 'proposed' | 'review';
  decision: Decision | null;
  verdict?: Verdict | null;
  reason?: string | null;
  statement?: string | null;
  proposed_statement?: string | null;
}

export interface JudgmentLine {
  id: string;
  statement: string | null;
  events: JudgmentEvent[];
  counts: Partial<Record<Verdict, number>>;
}

export interface BacktestCounts { support: number; weaken: number; mixed: number; insufficient: number; pending: number; decided: number; support_rate: number | null }
export interface JudgmentBacktest { windows: (BacktestCounts & { window: string })[]; total: BacktestCounts; judgments: number; never_reviewed: number; note: string }
export interface JudgmentTimeline { cik: string; current: string; judgments: JudgmentLine[]; stats?: JudgmentBacktest }

/** Each judgment of this company across research versions, proposal first, then every review. */
export async function getJudgmentTimeline(threadId: string) {
  const { data } = await api.get<JudgmentTimeline>(`/api/v1/threads/${threadId}/company-research/judgments/timeline`);
  return data;
}

export interface ResearchAlert {
  thread_id: string;
  workspace_id: string;
  title: string;
  filings: ResearchUpdates['filings'];
  new: string[];
  suggested_as_of: string | null;
  checked_at: string;
}

/** Every research with a new filing the user has not dismissed (Home's reminders). */
export async function getResearchAlerts(): Promise<ResearchAlert[]> {
  const { data } = await api.get<{ alerts: ResearchAlert[] }>('/api/v1/company-research/alerts');
  return data.alerts;
}

export async function dismissResearchAlert(threadId: string): Promise<void> {
  await api.post(`/api/v1/threads/${threadId}/company-research/alerts/dismiss`);
}
