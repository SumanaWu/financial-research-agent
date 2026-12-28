import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { useLocale } from '@/hooks/useLocale';
import { formatCalendarMonthDay } from '@/lib/format';
import { queryKeys } from '@/lib/queryKeys';
import { cancelSimOrder, type SimAccountState } from '../utils/api';
import { percent, shares, usd } from '../utils/format';

/** What waits for something: orders, reviews, corporate actions the account does not handle. */
export function Attention({ account, onSelect }: { account: SimAccountState; onSelect: (id: string) => void }) {
  const { t } = useTranslation();
  const locale = useLocale();
  const queryClient = useQueryClient();
  const cancel = useMutation({
    mutationFn: cancelSimOrder,
    onSettled: () => queryClient.invalidateQueries({ queryKey: queryKeys.simAccount.all }),
  });
  const spentOut = account.settings.auto_run && account.spend.spent_cny >= account.spend.limit_cny;
  const none = !account.open_orders.length && !account.decisions_due.length && !account.notices.length && !spentOut;
  if (none) return <p className="sim-quiet">{t('simAccount.nothingWaiting')}</p>;
  return (
    <ul className="sim-waiting">
      {account.open_orders.map((o) => (
        <li key={o.order_id}>
          <span>
            {t('simAccount.waitingOrder', { side: t(`orders.side.${o.side}`), quantity: shares(o.quantity, locale), symbol: o.symbol })}
            {o.limit_price !== null && ` ${t('simAccount.limitAt', { price: usd(o.limit_price, locale) })}`}
          </span>
          <button type="button" className="sim-link tap-target" disabled={cancel.isPending} onClick={() => cancel.mutate(o.order_id)}>
            {t('simAccount.cancelOrder')}
          </button>
        </li>
      ))}
      {account.decisions_due.map((d) => (
        <li key={d.decision_id}>
          <span>{t('simAccount.waitingReview', { action: t(`simAccount.action.${d.action}`), symbol: d.symbol, day: formatCalendarMonthDay(d.review_on, locale) })}</span>
          <button type="button" className="sim-link tap-target" onClick={() => onSelect(d.decision_id)}>{t('simAccount.look')}</button>
        </li>
      ))}
      {account.notices.map((n) => (
        <li key={`${n.symbol}:${n.kind}:${n.day}`}>
          <span>{t('simAccount.notice', { symbol: n.symbol ?? '', day: n.day ? formatCalendarMonthDay(n.day, locale) : '' })}</span>
        </li>
      ))}
      {spentOut && <li><span>{t('simAccount.spentOut')}</span></li>}
    </ul>
  );
}

/** The sectors as the profile feed names them. */
const SECTOR_KEY: Readonly<Record<string, string>> = {
  'Basic Materials': 'simAccount.sector.materials',
  'Communication Services': 'simAccount.sector.communication',
  'Consumer Cyclical': 'simAccount.sector.cyclical',
  'Consumer Defensive': 'simAccount.sector.defensive',
  Energy: 'simAccount.sector.energy',
  'Financial Services': 'simAccount.sector.financial',
  Healthcare: 'simAccount.sector.healthcare',
  Industrials: 'simAccount.sector.industrials',
  'Real Estate': 'simAccount.sector.realEstate',
  Technology: 'simAccount.sector.technology',
  Utilities: 'simAccount.sector.utilities',
};

function Meter({ label, used, limit, text }: { label: string; used: number; limit: number; text: string }) {
  const share = limit > 0 ? Math.min(1, used / limit) : 1;
  return (
    <li>
      <div className="sim-meter-head"><span>{label}</span><span className="sim-num">{text}</span></div>
      <div className="sim-meter" role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(share * 100)} aria-valuetext={text}>
        <i style={{ width: `${share * 100}%` }} data-full={share >= 1 || undefined} />
      </div>
    </li>
  );
}

/** How much of each limit the owner set is in use. Cash is a floor, so it is written rather than drawn. */
export function Limits({ account }: { account: SimAccountState }) {
  const { t } = useTranslation();
  const locale = useLocale();
  const r = account.room;
  const of = (used: number, limit: number) => `${percent(used, locale)} / ${percent(limit, locale)}`;
  return (
    <ul className="sim-meters">
      <Meter label={t('simAccount.limit.position')} used={r.largest_position.used} limit={r.largest_position.limit} text={of(r.largest_position.used, r.largest_position.limit)} />
      <Meter
        label={r.largest_sector.name ? t('simAccount.limit.sectorNamed', { name: SECTOR_KEY[r.largest_sector.name] ? t(SECTOR_KEY[r.largest_sector.name]) : r.largest_sector.name }) : t('simAccount.limit.sector')}
        used={r.largest_sector.used}
        limit={r.largest_sector.limit}
        text={of(r.largest_sector.used, r.largest_sector.limit)}
      />
      <Meter label={t('simAccount.limit.drawdown')} used={r.below_high.used} limit={r.below_high.limit} text={of(r.below_high.used, r.below_high.limit)} />
      <Meter label={t('simAccount.limit.orders')} used={r.orders_today.used} limit={r.orders_today.limit} text={`${r.orders_today.used} / ${r.orders_today.limit}`} />
      <li className="sim-meter-head"><span>{t('simAccount.limit.cash')}</span><span className="sim-num">{t('simAccount.limit.cashText', { used: percent(r.cash.used, locale), floor: percent(r.cash.limit, locale) })}</span></li>
    </ul>
  );
}
