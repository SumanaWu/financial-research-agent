import { useId, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { apiErrorDetailMessage } from '@/api/errors';
import { FieldError, HeaderButton } from '@/components/mcp/McpPrimitives';
import { Input } from '@/components/ui/input';
import { queryKeys } from '@/lib/queryKeys';
import { isImeComposing } from '@/lib/ime';
import { openSimAccount } from '../utils/api';

const DEFAULT_CASH = 100_000;
const MIN_CASH = 1_000;
const MAX_CASH = 100_000_000;

/** Before there is an account: what it is, how much it starts with, and the one button. */
export function OpenAccount({ available }: { available: boolean }) {
  const { t } = useTranslation();
  const id = useId();
  const queryClient = useQueryClient();
  const [cash, setCash] = useState(String(DEFAULT_CASH));
  const amount = Number(cash.replaceAll(',', ''));
  const valid = Number.isFinite(amount) && amount >= MIN_CASH && amount <= MAX_CASH;
  const open = useMutation({
    mutationFn: () => openSimAccount(amount),
    onSuccess: async (answer) => {
      queryClient.setQueryData(queryKeys.simAccount.snapshot(), answer);
      await queryClient.invalidateQueries({ queryKey: queryKeys.simAccount.all });
    },
  });
  if (!available) return <div className="dot-grid sim-invite"><p>{t('simAccount.open.noFeed')}</p></div>;
  return (
    <div className="dot-grid sim-invite">
      <p>{t('simAccount.open.what')}</p>
      <div className="sim-invite-row">
        <label htmlFor={id}>{t('simAccount.open.cash')}</label>
        <Input
          id={id}
          className="h-8 w-36 text-right tabular-nums"
          inputMode="numeric"
          value={cash}
          aria-invalid={!valid}
          onChange={(e) => setCash(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter' && valid && !open.isPending && !isImeComposing(e)) open.mutate(); }}
        />
        <HeaderButton variant="primary" disabled={!valid || open.isPending} onClick={() => open.mutate()}>{t('simAccount.open.action')}</HeaderButton>
      </div>
      <FieldError error={!valid ? { message: t('simAccount.open.range') } : open.error ? { message: apiErrorDetailMessage(open.error) || t('simAccount.failed') } : undefined} />
    </div>
  );
}
