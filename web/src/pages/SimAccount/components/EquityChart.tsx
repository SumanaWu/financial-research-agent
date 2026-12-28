import { useEffect, useMemo, useRef, useState } from 'react';
import { AreaSeries, LineSeries, LineStyle } from 'lightweight-charts';
import type { MouseEventParams } from 'lightweight-charts';
import { useTranslation } from 'react-i18next';
import { useLocale } from '@/hooks/useLocale';
import { canvasChartOptions, mountCanvasChart, useCanvasTheme } from '@/pages/ChatAgent/components/charts/canvasChart';
import { formatCalendarMonthDay } from '@/lib/format';
import { cn } from '@/lib/utils';
import type { SimCurveDay, SimDecision } from '../utils/api';
import { isDue, marksOf, shapeOf } from '../utils/markers';

const HEIGHT = 280;
const STACK_PX = 16;

/**
 * The account's value beside the same money in the benchmark, with every
 * decision on the line at the day it was made. The decisions are buttons over
 * the canvas rather than marks in it, so a keyboard and a screen reader reach
 * them, and opening one reads its reasons below.
 */
export function EquityChart({
  days,
  decisions,
  benchmark,
  today,
  selected,
  onSelect,
  onDay,
}: {
  days: readonly SimCurveDay[];
  decisions: readonly SimDecision[];
  benchmark: string;
  today: string;
  selected: string | null;
  onSelect: (id: string) => void;
  /** The day under the pointer, null when it leaves. */
  onDay: (day: SimCurveDay | null) => void;
}) {
  const { t } = useTranslation();
  const locale = useLocale();
  const theme = useCanvasTheme();
  const host = useRef<HTMLDivElement>(null);
  const marks = useMemo(() => marksOf(days, decisions), [days, decisions]);
  const [places, setPlaces] = useState<Record<string, { x: number; y: number }>>({});

  useEffect(() => {
    const el = host.current;
    if (!el || !days.length) return undefined;
    const options = canvasChartOptions(theme, false);
    const { chart, dispose } = mountCanvasChart(el, HEIGHT, {
      ...options,
      rightPriceScale: { ...options.rightPriceScale, scaleMargins: { top: 0.12, bottom: 0.1 } },
      localization: { locale, priceFormatter: (v: number) => Math.round(v).toLocaleString(locale) },
      handleScroll: false,
      handleScale: false,
    });
    const other = chart.addSeries(LineSeries, { color: theme.text, lineWidth: 1, lineStyle: LineStyle.Dashed, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
    const own = chart.addSeries(AreaSeries, { lineColor: theme.ink, lineWidth: 2, topColor: 'transparent', bottomColor: 'transparent', priceLineVisible: false, lastValueVisible: false, crosshairMarkerRadius: 4 });
    other.setData(days.map((d) => ({ time: d.day, value: d.benchmark })));
    own.setData(days.map((d) => ({ time: d.day, value: d.equity })));
    chart.timeScale().fitContent();

    const byDay = new Map(days.map((d) => [d.day, d]));
    const move = (p: MouseEventParams) => onDay((p.point && p.time && byDay.get(String(p.time))) || null);
    const place = () => {
      const found: Record<string, { x: number; y: number }> = {};
      for (const m of marks) {
        const x = chart.timeScale().timeToCoordinate(m.day);
        const y = own.priceToCoordinate(m.value);
        if (x !== null && y !== null) found[m.decision.decision_id] = { x, y: y - m.nth * STACK_PX };
      }
      setPlaces(found);
    };
    chart.subscribeCrosshairMove(move);
    // Both scales settle after the first paint and again on every resize.
    chart.timeScale().subscribeSizeChange(place);
    chart.timeScale().subscribeVisibleTimeRangeChange(place);
    const frame = requestAnimationFrame(place);
    return () => {
      cancelAnimationFrame(frame);
      dispose();
    };
  }, [days, marks, theme, locale, onDay]);

  return (
    <div>
      <div className="sim-chart" onPointerLeave={() => onDay(null)}>
        <div ref={host} aria-hidden="true" />
        {marks.map(({ decision: d }) => {
          const at = places[d.decision_id];
          if (!at) return null;
          const due = isDue(d, today);
          return (
            <button
              key={d.decision_id}
              type="button"
              className={cn('sim-mark tap-target', selected === d.decision_id && 'is-selected')}
              data-shape={shapeOf(d.action)}
              data-due={due || undefined}
              style={{ left: at.x, top: at.y }}
              onClick={() => onSelect(d.decision_id)}
              title={`${t(`simAccount.action.${d.action}`)} ${d.symbol}`}
              aria-label={[
                formatCalendarMonthDay(d.made_at.slice(0, 10), locale), t(`simAccount.action.${d.action}`), d.symbol, due ? t('simAccount.reviewDue') : '',
              ].filter(Boolean).join(' ')}
            />
          );
        })}
      </div>
      <ul className="sim-legend">
        <li><i className="sim-key-line" />{t('simAccount.legend.account')}</li>
        <li><i className="sim-key-line is-dashed" />{t('simAccount.legend.benchmark', { symbol: benchmark })}</li>
        {marks.length > 0 && (
          <>
            <li><i className="sim-key-mark" data-shape="in" />{t('simAccount.legend.in')}</li>
            <li><i className="sim-key-mark" data-shape="out" />{t('simAccount.legend.out')}</li>
            <li><i className="sim-key-mark" data-shape="still" />{t('simAccount.legend.still')}</li>
            <li><i className="sim-key-mark" data-shape="in" data-due />{t('simAccount.legend.due')}</li>
          </>
        )}
      </ul>
    </div>
  );
}
