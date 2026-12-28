import { useMemo, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useNavigate } from 'react-router';
import { useTranslation } from 'react-i18next';
import { AnimatePresence } from '@/lib/framer';
import { Eye, EyeOff, Receipt, SlidersHorizontal } from 'lucide-react';
import { HeaderButton, ListError, ListSkeleton } from '@/components/mcp/McpPrimitives';
import { useValuesHidden } from '@/components/orders/valuesHidden';
import { useLocale } from '@/hooks/useLocale';
import { useNow } from '@/hooks/useNow';
import { formatCalendarDay } from '@/lib/format';
import { queryKeys } from '@/lib/queryKeys';
import { useScrollMemory } from '@/lib/scrollMemory';
import { Attention, Limits } from './components/Attention';
import { Decisions } from './components/Decisions';
import { EquityChart } from './components/EquityChart';
import { Holdings } from './components/Holdings';
import { OpenAccount } from './components/OpenAccount';
import { SettingsDialog } from './components/SettingsDialog';
import { getSimAccount, getSimCurve, type SimAccountState, type SimCurveDay } from './utils/api';
import { cny, HIDDEN, moveColor, signedPercent, signedUsd, usd } from './utils/format';
import { newYorkDay } from './utils/markers';
import './SimAccount.css';

const REFRESH_MS = 30_000;

/** The figures at the top: now, or the day under the pointer on the curve. */
function Headline({ account, day, days, today, hidden }: { account: SimAccountState; day: SimCurveDay | null; days: readonly SimCurveDay[]; today: string; hidden: boolean }) {
  const { t } = useTranslation();
  const locale = useLocale();
  const at = day ? days.indexOf(day) : -1;
  const before = at > 0 ? days[at - 1].equity : null;
  const equity = day ? day.equity : account.equity;
  const move = day ? (before === null ? null : day.equity - before) : account.day_change;
  const movePct = day ? (before ? day.equity / before - 1 : null) : account.day_change_pct;
  const total = day ? day.equity / account.opening_cash - 1 : account.total_return;
  const bench = day ? day.benchmark / account.opening_cash - 1 : account.benchmark_return;
  return (
    <div className="sim-headline">
      <div className="sim-equity">{hidden ? HIDDEN : usd(equity, locale)}</div>
      <dl>
        <div>
          <dt>{day || account.day !== today ? formatCalendarDay(day?.day ?? account.day, locale) : t('simAccount.today')}</dt>
          <dd style={{ color: moveColor(move) }}>
            {move === null || movePct === null ? '–' : hidden ? signedPercent(movePct, locale) : `${signedUsd(move, locale)} (${signedPercent(movePct, locale)})`}
          </dd>
        </div>
        <div><dt>{t('simAccount.sinceOpening')}</dt><dd style={{ color: moveColor(total) }}>{signedPercent(total, locale)}</dd></div>
        <div><dt>{t('simAccount.sameIn', { symbol: account.benchmark })}</dt><dd>{signedPercent(bench, locale)}</dd></div>
      </dl>
    </div>
  );
}

/**
 * /sim-account: the simulated stock account. Its curve carries every decision
 * at the day it was made, which is what the page is for: whether the reasons
 * held, not only what the money did.
 */
function SimAccount() {
  const { t } = useTranslation();
  const locale = useLocale();
  const navigate = useNavigate();
  const pageRef = useRef<HTMLDivElement>(null);
  useScrollMemory(pageRef, 'page:sim-account');
  const [hidden, toggleHidden] = useValuesHidden();
  const [day, setDay] = useState<SimCurveDay | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const today = newYorkDay(useNow());

  const answer = useQuery({ queryKey: queryKeys.simAccount.snapshot(), queryFn: getSimAccount, refetchInterval: REFRESH_MS });
  const account = answer.data?.account ?? null;
  const curve = useQuery({ queryKey: queryKeys.simAccount.curve(), queryFn: getSimCurve, enabled: !!account, staleTime: 60_000, refetchInterval: 5 * 60_000 });

  // Today's point is live until its row is written after the close.
  const session = account?.day ?? today;
  const equity = account?.equity;
  const bench = account ? account.opening_cash * (1 + account.benchmark_return) : undefined;
  const days = useMemo(() => {
    const closed = curve.data?.days ?? [];
    if (equity === undefined || bench === undefined || !closed.length || closed[closed.length - 1].day >= session) return closed;
    return [...closed, { day: session, equity, benchmark: bench }];
  }, [curve.data, equity, bench, session]);
  const decisions = curve.data?.decisions ?? NO_DECISIONS;

  return (
    <div className="sim-page">
      <div className="chrome-drag-strip" aria-hidden="true" />
      <div ref={pageRef} className="sim-scroll">
        <div className="sim-container">
          <header className="sim-header">
            <div className="min-w-0">
              <h1>{t('simAccount.title')}</h1>
              <p>{t('simAccount.description')}</p>
            </div>
            {account && (
              <div className="flex flex-wrap gap-2 justify-end">
                <HeaderButton icon={hidden ? EyeOff : Eye} onClick={toggleHidden} aria-pressed={hidden}>{t(hidden ? 'orders.showValues' : 'orders.hideValues')}</HeaderButton>
                <HeaderButton icon={Receipt} onClick={() => navigate('/orders?vendor=simulated')}>{t('simAccount.orders')}</HeaderButton>
                <HeaderButton icon={SlidersHorizontal} onClick={() => setSettingsOpen(true)}>{t('simAccount.settings.button')}</HeaderButton>
              </div>
            )}
          </header>

          {answer.isLoading ? <ListSkeleton rows={6} />
            : !account ? (answer.error ? <ListError>{t('simAccount.loadFailed')}</ListError> : <OpenAccount available={answer.data?.available ?? false} />)
              : (
                <>
                  <section className="sim-main-card" aria-label={t('simAccount.title')}>
                    <div className="sim-top">
                      <Headline account={account} day={day} days={days} today={today} hidden={hidden} />
                      <p className="sim-run">
                        {t(account.settings.auto_run ? 'simAccount.autoOn' : 'simAccount.autoOff')}
                        <span className="sim-num">{t('simAccount.spentToday', { spent: cny(account.spend.spent_cny, locale), limit: cny(account.spend.limit_cny, locale) })}</span>
                      </p>
                    </div>
                    {account.prices_late && <p className="sim-late">{t('simAccount.pricesLate')}</p>}
                    {days.length > 1 ? (
                      <EquityChart
                        days={days} decisions={decisions} benchmark={account.benchmark} today={today}
                        selected={selected} onSelect={setSelected} onDay={setDay}
                      />
                    ) : <p className="sim-quiet sim-chart-empty">{t('simAccount.noCurve')}</p>}
                  </section>

                  <div className="sim-columns">
                    <section>
                      <h2>{t('simAccount.holdings')}</h2>
                      <Holdings account={account} today={today} hidden={hidden} />
                    </section>
                    <aside>
                      <section>
                        <h2>{t('simAccount.waiting')}</h2>
                        <Attention account={account} onSelect={setSelected} />
                      </section>
                      <section>
                        <h2>{t('simAccount.limits')}</h2>
                        <Limits account={account} />
                      </section>
                    </aside>
                  </div>

                  <section>
                    <h2>{t('simAccount.decisions')}</h2>
                    {curve.error ? <ListError>{t('simAccount.loadFailed')}</ListError>
                      : decisions.length ? <Decisions decisions={decisions} benchmark={account.benchmark} today={today} hidden={hidden} selected={selected} onSelect={setSelected} />
                        : <p className="sim-quiet">{t('simAccount.noDecisions')}</p>}
                  </section>
                </>
              )}
        </div>
      </div>
      <AnimatePresence>
        {settingsOpen && account && <SettingsDialog settings={account.settings} onClose={() => setSettingsOpen(false)} />}
      </AnimatePresence>
    </div>
  );
}

const NO_DECISIONS: readonly never[] = [];

export default SimAccount;
