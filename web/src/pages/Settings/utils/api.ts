import { api } from '@/api/client';

/** What a day's runs were spent on. */
export const USAGE_KINDS = ['own', 'research', 'sim', 'automation'] as const;
export type UsageKind = (typeof USAGE_KINDS)[number];

export type UsageDay = { day: string; runs: number } & Record<UsageKind, number>;

export interface Usage {
  currency: 'CNY';
  days: UsageDay[];
}

export interface DataSource {
  source: 'deepseek' | 'sec' | 'alpaca' | 'yahoo' | 'fred';
  state: 'ok' | 'failing' | 'unused' | 'unset';
  /** Epoch seconds of its last answer. */
  ok_at: number | null;
  problem?: string | null;
}

export async function getUsage(days: number, tz: string): Promise<Usage> {
  return (await api.get<Usage>('/api/v1/account/usage', { params: { days, tz } })).data;
}

export async function getUsageCsv(tz: string): Promise<string> {
  return (await api.get<string>('/api/v1/account/usage.csv', { params: { tz }, responseType: 'text' })).data;
}

export async function getDataSources(): Promise<DataSource[]> {
  return (await api.get<{ sources: DataSource[] }>('/api/v1/account/sources')).data.sources;
}
