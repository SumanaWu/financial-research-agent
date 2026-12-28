import { createFormatter } from '@/lib/format';

export const usd = createFormatter({ style: 'currency', currency: 'USD', currencyDisplay: 'narrowSymbol', minimumFractionDigits: 2, maximumFractionDigits: 2 });
export const signedUsd = createFormatter({
  style: 'currency', currency: 'USD', currencyDisplay: 'narrowSymbol', minimumFractionDigits: 2, maximumFractionDigits: 2, signDisplay: 'exceptZero',
});
export const cny = createFormatter({ style: 'currency', currency: 'CNY', currencyDisplay: 'narrowSymbol', minimumFractionDigits: 0, maximumFractionDigits: 2 });
export const percent = createFormatter({ style: 'percent', minimumFractionDigits: 1, maximumFractionDigits: 1 });
export const signedPercent = createFormatter({ style: 'percent', minimumFractionDigits: 2, maximumFractionDigits: 2, signDisplay: 'exceptZero' });
export const shares = createFormatter({ maximumFractionDigits: 4 });

/** Up and down in the market's colours; no move in neither. */
export function moveColor(value: number | null | undefined): string | undefined {
  if (!value) return undefined;
  return value > 0 ? 'var(--color-profit)' : 'var(--color-loss)';
}

/** What an amount reads as while amounts are hidden. */
export const HIDDEN = '••••';
export const NONE = '–';
