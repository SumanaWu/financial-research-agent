import { useTranslation } from 'react-i18next';
import { TickerLabel } from '@/components/TickerLogo';
import { useLocale } from '@/hooks/useLocale';
import { formatCalendarMonthDay, formatTimestamp } from '@/lib/format';
import type { SimAccountState } from '../utils/api';
import { HIDDEN, moveColor, NONE, percent, shares, signedPercent, usd } from '../utils/format';

/** What the account holds, largest first, and its cash. */
export function Holdings({ account, today, hidden }: { account: SimAccountState; today: string; hidden: boolean }) {
  const { t } = useTranslation();
  const locale = useLocale();
  const money = (v: number) => (hidden ? HIDDEN : usd(v, locale));
  return (
    <div className="sim-table-scroll">
      <table className="sim-table">
        <thead>
          <tr>
            <th>{t('simAccount.col.symbol')}</th>
            <th className="sim-num">{t('simAccount.col.quantity')}</th>
            <th className="sim-num">{t('simAccount.col.cost')}</th>
            <th className="sim-num">{t('simAccount.col.price')}</th>
            <th className="sim-num">{account.day === today ? t('simAccount.col.today') : formatCalendarMonthDay(account.day, locale)}</th>
            <th className="sim-num">{t('simAccount.col.gain')}</th>
            <th className="sim-num">{t('simAccount.col.value')}</th>
            <th className="sim-num">{t('simAccount.col.weight')}</th>
          </tr>
        </thead>
        <tbody>
          {account.holdings.map((h) => (
            <tr key={h.symbol}>
              <td><TickerLabel symbol={h.symbol} /></td>
              <td className="sim-num">{hidden ? HIDDEN : shares(h.quantity, locale)}</td>
              <td className="sim-num">{usd(h.average_cost, locale)}</td>
              <td className="sim-num" title={h.as_of ? t('simAccount.priceFrom', { venue: h.venue ?? '', time: formatTimestamp(h.as_of, locale) }) : t('simAccount.priceAtClose')}>
                {usd(h.price, locale)}
              </td>
              <td className="sim-num" style={{ color: moveColor(h.day_pct) }}>{h.day_pct === null ? NONE : signedPercent(h.day_pct, locale)}</td>
              <td className="sim-num" style={{ color: moveColor(h.gain) }}>{signedPercent(h.gain_pct, locale)}</td>
              <td className="sim-num">{money(h.value)}</td>
              <td className="sim-num">{percent(h.weight, locale)}</td>
            </tr>
          ))}
          <tr>
            <td>{t('simAccount.cash')}</td>
            <td /><td /><td /><td /><td />
            <td className="sim-num">{money(account.cash)}</td>
            <td className="sim-num">{percent(account.room.cash.used, locale)}</td>
          </tr>
        </tbody>
      </table>
    </div>
  );
}
