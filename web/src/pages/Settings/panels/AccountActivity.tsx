import { useState } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import { HeaderButton } from '@/components/mcp/McpPrimitives';
import { SkeletonBar } from '@/components/ui/skeleton';
import { useHomeTimezone } from '@/hooks/useHomeTimezone';
import { useLocale } from '@/hooks/useLocale';
import { useNow } from '@/hooks/useNow';
import { useSimAccountOpen } from '@/hooks/useSimAccountOpen';
import { downloadText } from '@/lib/downloadText';
import { createFormatter, formatCalendarDay, formatCalendarMonthDay, relativeTime } from '@/lib/format';
import { queryKeys } from '@/lib/queryKeys';
import { TRADING_PERMISSION_HREF } from '@/lib/tradingPermission';
import { SettingRow, SettingsCardBody, SettingsGroup } from '../components/SettingsLayout';
import { useSettingCopy } from '../components/useSettingCopy';
import { SETTINGS } from '../sections';
import { getDataSources, getUsage, getUsageCsv, USAGE_KINDS, type UsageDay } from '../utils/api';
import './AccountActivity.css';

const DAYS = 30;
const yuan = createFormatter({ style: 'currency', currency: 'CNY', currencyDisplay: 'narrowSymbol', minimumFractionDigits: 2, maximumFractionDigits: 2 });

const totalOf = (d: UsageDay) => USAGE_KINDS.reduce((sum, k) => sum + d[k], 0);

/** What the last month cost, a bar a day, split by what it was spent on. */
export function UsageGroup() {
  const { t } = useTranslation();
  const locale = useLocale();
  const tz = useHomeTimezone();
  const { data, error } = useQuery({ queryKey: queryKeys.account.usage(DAYS, tz), queryFn: () => getUsage(DAYS, tz), staleTime: 60_000 });
  const [at, setAt] = useState<string | null>(null);
  const download = useMutation({ mutationFn: async () => downloadText('usage.csv', await getUsageCsv(tz), 'text/csv') });
  const days = data?.days ?? [];
  const day = days.find((d) => d.day === at) ?? null;
  const top = Math.max(...days.map(totalOf), 0.01);
  const shown = (kind: (typeof USAGE_KINDS)[number]) => (day ? day[kind] : days.reduce((sum, d) => sum + d[kind], 0));
  const sum = USAGE_KINDS.reduce((s, k) => s + shown(k), 0);

  return (
    <SettingsGroup
      title={t(SETTINGS.accountUsage.labelKey)}
      description={t(SETTINGS.accountUsage.descKey)}
      action={<HeaderButton onClick={() => download.mutate()} disabled={download.isPending}>{t('settings.accountUsage.export')}</HeaderButton>}
    >
      <SettingsCardBody id={SETTINGS.accountUsage.anchor}>
        {error ? <p className="usage-quiet">{t('settings.accountUsage.failed')}</p> : !data ? <SkeletonBar className="h-40 w-full" /> : (
          <>
            <div className="usage-head">
              <span className="usage-quiet">{day ? formatCalendarDay(day.day, locale) : t('settings.accountUsage.lastDays', { count: DAYS })}</span>
              <strong>{yuan(sum, locale)}</strong>
            </div>
            <div className="usage-bars" onPointerLeave={() => setAt(null)}>
              {days.map((d) => (
                <button
                  key={d.day}
                  type="button"
                  className="usage-day"
                  onPointerEnter={() => setAt(d.day)}
                  onFocus={() => setAt(d.day)}
                  onBlur={() => setAt(null)}
                  onClick={() => setAt(d.day)}
                  aria-label={`${formatCalendarDay(d.day, locale)} ${yuan(totalOf(d), locale)}`}
                >
                  <span className="usage-stack" style={{ height: `${(totalOf(d) / top) * 100}%` }}>
                    {USAGE_KINDS.map((k) => d[k] > 0 && <i key={k} data-kind={k} style={{ flexGrow: d[k] }} />)}
                  </span>
                </button>
              ))}
            </div>
            <div className="usage-ends"><span>{formatCalendarMonthDay(days[0].day, locale)}</span><span>{formatCalendarMonthDay(days[days.length - 1].day, locale)}</span></div>
            <ul className="usage-kinds">
              {USAGE_KINDS.map((k) => (
                <li key={k}>
                  <i data-kind={k} />
                  <span>{t(`settings.accountUsage.kind.${k}`)}</span>
                  <span className="usage-amount">{yuan(shown(k), locale)}</span>
                </li>
              ))}
            </ul>
          </>
        )}
      </SettingsCardBody>
    </SettingsGroup>
  );
}

/** Each source of data: whether it answers, since when, and what is missing without it. */
export function DataSourcesGroup() {
  const { t } = useTranslation();
  const locale = useLocale();
  const now = useNow();
  const { data, error } = useQuery({ queryKey: queryKeys.account.sources(), queryFn: getDataSources, staleTime: 30_000 });
  return (
    <SettingsGroup title={t(SETTINGS.dataSources.labelKey)} description={t(SETTINGS.dataSources.descKey)}>
      {error && <SettingsCardBody id={SETTINGS.dataSources.anchor}><p className="usage-quiet">{t('settings.dataSources.failed')}</p></SettingsCardBody>}
      {data?.map((s, i) => (
        <SettingRow key={s.source} id={i === 0 ? SETTINGS.dataSources.anchor : undefined} inline label={t(`settings.dataSources.name.${s.source}`)} description={t(`settings.dataSources.use.${s.source}`)}>
          <span className="source-state" data-state={s.state}>
            {t(`settings.dataSources.state.${s.state}`)}
            {s.ok_at !== null && <span className="usage-quiet">{relativeTime(s.ok_at * 1000, locale, now)}</span>}
          </span>
        </SettingRow>
      ))}
      {data && <SettingsCardBody><p className="usage-quiet">{t('settings.dataSources.fredNotice')}</p></SettingsCardBody>}
    </SettingsGroup>
  );
}

/** Where orders can go: the simulated account, and how far the agent may act at a real broker. */
export function TradingGroup() {
  const { t } = useTranslation();
  const copy = useSettingCopy();
  const open = useSimAccountOpen();
  return (
    <SettingsGroup title={t('settings.tradingGroup')}>
      <SettingRow {...copy(SETTINGS.simAccount)}>
        <Link className="settings-link" to="/sim-account">{t(open ? 'settings.simAccountView' : 'settings.simAccountOpen')}</Link>
      </SettingRow>
      <SettingRow label={t('settings.tradingPermission.title')} description={t('settings.tradingPermission.desc')}>
        <Link className="settings-link" to={TRADING_PERMISSION_HREF}>{t('settings.tradingPermissionView')}</Link>
      </SettingRow>
    </SettingsGroup>
  );
}
