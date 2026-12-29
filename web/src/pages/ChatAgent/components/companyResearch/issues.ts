import type { TFunction } from 'i18next';

/** The checker's gap and error codes, said in the reader's language. Unknown
 *  wording falls through unchanged, so a new check still shows something. */
const RULES: ReadonlyArray<[RegExp, string, (m: RegExpMatchArray) => Record<string, string>]> = [
  [/^Narrative analysis not supplied$/, 'noAnalysis', () => ({})],
  [/^(\d+) analysis claims removed/, 'claimsRemoved', m => ({ count: m[1] })],
  [/^(\d{4}-\d{2}-\d{2}):([a-z_]+)$/, 'missingMetric', m => ({ date: m[1], metric: m[2] })],
  [/^Analysis section unavailable:(\w+)/, 'sectionMissing', m => ({ section: m[1] })],
  [/^Workbook recalculation not verified$/, 'workbookUnchecked', () => ({})],
  [/^Only (\d+) fiscal quarters available/, 'fewQuarters', m => ({ count: m[1] })],
  [/^Quarterly values unavailable: (.*)$/, 'quarterValues', m => ({ items: m[1] })],
  [/^Workflow did not finish: (.*)$/, 'unfinished', m => ({ detail: m[1] })],
  [/^Historical market data and valuation/, 'noValuation', () => ({})],
  [/^Foreign private issuer: /, 'foreign', () => ({})],
  [/^Valuation unavailable: no price or share count/, 'valuationNoData', () => ({})],
  [/^Valuation unavailable: market data unavailable/, 'valuationNoMarket', () => ({})],
  [/^Valuation unavailable: foreign private issuer/, 'valuationForeign', () => ({})],
  [/^Filing document too large to read: (.*)$/, 'documentTooLarge', m => ({ accession: m[1] })],
  [/^Filing sections not read: (.*)$/, 'sectionsUnread', m => ({ filings: m[1] })],
  [/^Valuation unavailable: (.*)$/, 'valuationReason', m => ({ reason: m[1] })],
  [/^Peer data unavailable: (\d+)$/, 'peerMissing', m => ({ cik: m[1] })],
  [/^Financial company: /, 'financial', () => ({})],
  [/^Fewer than three fiscal years available$/, 'fewYears', () => ({})],
  [/^Fewer than two fiscal years in the research range$/, 'fewYearsRange', () => ({})],
  [/^Quarterly data starts after the research start: (.*)$/, 'quarterStart', m => ({ date: m[1] })],
  [/^Unsupported capital expenditure sign:(.*)$/, 'capexSign', m => ({ period: m[1] })],
  [/^Balance sheet item without a standard tag:(.*)$/, 'balanceItem', m => ({ period: m[1] })],
  [/^workbook_formula_errors$/, 'formulaErrors', () => ({})],
  [/^file_changed:(.*)$/, 'fileChanged', m => ({ name: m[1] })],
  [/^scope_mismatch/, 'scopeMismatch', () => ({})],
  [/^calculation_mismatch$/, 'calculationMismatch', () => ({})],
  [/^balance_sheet_mismatch:(.*)$/, 'balanceMismatch', m => ({ period: m[1] })],
  [/^(?:invalid_value|future_source):(.*)$/, 'badSource', m => ({ id: m[1] })],
  [/^(?:invalid_analysis_\w+|missing_evidence):(\w+)/, 'badAnalysis', m => ({ section: m[1] })],
];

const SECTIONS = new Set(['business', 'trends', 'risks', 'changes', 'peers', 'valuation']);

const METRICS = new Set(['revenue', 'net_income', 'assets', 'liabilities', 'equity', 'operating_cashflow', 'capex']);

function metricName(t: TFunction, key: string): string {
  return METRICS.has(key) ? t(`companyResearch.issue.metric.${key}`) : key;
}

export function describeIssue(t: TFunction, text: string): string {
  for (const [pattern, key, values] of RULES) {
    const match = text.match(pattern);
    if (!match) continue;
    const params = values(match);
    if (params.section) params.section = SECTIONS.has(params.section) ? t(`companyResearch.section.${params.section}`) : params.section;
    if (params.metric) params.metric = metricName(t, params.metric);
    if (params.items) params.items = params.items.replace(/:([a-z_]+)/g, (_, key: string) => ` ${metricName(t, key)}`);
    // "20-F 2025-12-31 (mdna+notes)": the sections by name.
    if (params.filings) params.filings = params.filings.replace(/\(([a-z+]+)\)/g, (_, keys: string) => `(${keys.split('+').map(k => t(`companyResearch.issue.filingSection.${k}`)).join(' / ')})`);
    return t(`companyResearch.issue.${key}`, params);
  }
  return text;
}
