import { useEffect, useRef } from 'react';
import { ChevronRight } from 'lucide-react';
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import { useLocale } from '@/hooks/useLocale';
import { TagBadge } from '@/components/mcp/McpPrimitives';
import { formatCalendarDay, formatCalendarMonthDay } from '@/lib/format';
import { cn } from '@/lib/utils';
import type { SimDecision } from '../utils/api';
import { HIDDEN, moveColor, NONE, shares, signedPercent, usd } from '../utils/format';
import { isDue, newYorkDay } from '../utils/markers';

function Detail({ d, benchmark, hidden }: { d: SimDecision; benchmark: string; hidden: boolean }) {
  const { t } = useTranslation();
  const locale = useLocale();
  const s = d.since;
  return (
    <dl className="sim-detail">
      <dt>{t('simAccount.decision.reason')}</dt><dd>{d.reason}</dd>
      <dt>{t('simAccount.decision.objection')}</dt><dd>{d.objection}</dd>
      <dt>{t('simAccount.decision.wrongIf')}</dt><dd>{d.wrong_if}</dd>
      {d.filled_price !== null && d.filled_quantity !== null && (
        <>
          <dt>{t('simAccount.decision.filled')}</dt>
          <dd>{t('simAccount.decision.filledAt', { quantity: hidden ? HIDDEN : shares(d.filled_quantity, locale), price: usd(d.filled_price, locale) })}</dd>
        </>
      )}
      {s && s.return !== null && s.benchmark !== null && (
        <>
          <dt>{t(d.reviewed_at ? 'simAccount.decision.untilReview' : 'simAccount.decision.since')}</dt>
          <dd>{t('simAccount.decision.moved', { symbol: d.symbol, own: signedPercent(s.return, locale), benchmark, other: signedPercent(s.benchmark, locale) })}</dd>
        </>
      )}
      {d.review && (
        <>
          <dt>{t('simAccount.decision.review')}</dt>
          <dd>{`${t(`simAccount.verdict.${d.review.verdict}`)}${t('simAccount.decision.because', { because: t(`simAccount.because.${d.review.because}`) })}${d.review.lesson}`}</dd>
        </>
      )}
      {d.thread_id && (
        <>
          <dt />
          <dd><Link className="underline underline-offset-2" to={`/chat/t/${d.thread_id}`}>{t('simAccount.decision.openThread')}</Link></dd>
        </>
      )}
    </dl>
  );
}

/** Every decision with its reasons, newest first. One is open at a time; the chart opens it too. */
export function Decisions({
  decisions,
  benchmark,
  today,
  hidden,
  selected,
  onSelect,
}: {
  decisions: readonly SimDecision[];
  benchmark: string;
  today: string;
  hidden: boolean;
  selected: string | null;
  onSelect: (id: string | null) => void;
}) {
  const { t } = useTranslation();
  const locale = useLocale();
  const open = useRef<HTMLLIElement>(null);
  useEffect(() => {
    if (selected) open.current?.scrollIntoView?.({ block: 'nearest' });
  }, [selected]);
  return (
    <>
      <p className="sim-decisions-head">{t('simAccount.excess', { symbol: benchmark })}</p>
      <ul className="sim-decisions">
        {decisions.map((d) => {
          const isOpen = d.decision_id === selected;
          const excess = d.since?.excess ?? null;
          return (
            <li key={d.decision_id} ref={isOpen ? open : undefined}>
              <button type="button" className="sim-decision" aria-expanded={isOpen} onClick={() => onSelect(isOpen ? null : d.decision_id)}>
                <ChevronRight className={cn('sim-chevron', isOpen && 'is-open')} aria-hidden="true" />
                <span className="sim-decision-day">{formatCalendarMonthDay(newYorkDay(d.made_at), locale)}</span>
                <span className="sim-decision-what">{t(`simAccount.action.${d.action}`)} <strong>{d.symbol}</strong></span>
                <span className="sim-decision-why">{d.reason}</span>
                <span className="sim-decision-end">
                  {d.review
                    ? t(`simAccount.verdict.${d.review.verdict}`)
                    : isDue(d, today)
                      ? <TagBadge tone="warning">{t('simAccount.reviewDue')}</TagBadge>
                      : t('simAccount.reviewOn', { day: formatCalendarDay(d.review_on, locale) })}
                </span>
                <span className="sim-num sim-decision-excess" style={{ color: moveColor(excess) }}>
                  {excess === null ? NONE : signedPercent(excess, locale)}
                </span>
              </button>
              {isOpen && <Detail d={d} benchmark={benchmark} hidden={hidden} />}
            </li>
          );
        })}
      </ul>
    </>
  );
}
