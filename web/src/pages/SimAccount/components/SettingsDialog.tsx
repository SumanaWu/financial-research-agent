import { useId, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { apiErrorDetailMessage } from '@/api/errors';
import { FieldError, HeaderButton } from '@/components/mcp/McpPrimitives';
import { Input } from '@/components/ui/input';
import { ModalShell } from '@/components/ui/ModalShell';
import { ToggleSwitch } from '@/components/ui/switch';
import ConfirmDialog from '@/pages/Dashboard/components/ConfirmDialog';
import { queryKeys } from '@/lib/queryKeys';
import { downloadText } from '@/lib/downloadText';
import { changeSimAccount, closeSimAccount, exportSimAccount, type SimExport, type SimSettings } from '../utils/api';

type NumberKey = 'max_position' | 'max_sector' | 'min_cash' | 'max_drawdown' | 'max_orders_a_day' | 'daily_cny';

/** Each number as it is typed, and the range the server takes. Shares are typed as percents. */
const FIELDS: readonly { key: NumberKey; percent?: boolean; min: number; max: number }[] = [
  { key: 'max_position', percent: true, min: 1, max: 100 },
  { key: 'max_sector', percent: true, min: 1, max: 100 },
  { key: 'min_cash', percent: true, min: 0, max: 99 },
  { key: 'max_drawdown', percent: true, min: 1, max: 100 },
  { key: 'max_orders_a_day', min: 1, max: 50 },
  { key: 'daily_cny', min: 0, max: 1000 },
];
const EXPORTS: readonly SimExport[] = ['ledger', 'decisions', 'spend'];

/** What the owner decides and no agent can: limits, approvals, automatic runs and their daily cost. */
export function SettingsDialog({ settings, onClose }: { settings: SimSettings; onClose: () => void }) {
  const { t } = useTranslation();
  const id = useId();
  const queryClient = useQueryClient();
  const [typed, setTyped] = useState<Partial<Record<NumberKey, string>>>({});
  const [switches, setSwitches] = useState<{ auto_run?: boolean; auto_approve?: boolean }>({});
  const [closing, setClosing] = useState(false);

  const shown = (f: (typeof FIELDS)[number]) => typed[f.key] ?? String(f.percent ? Math.round(settings[f.key] * 1000) / 10 : settings[f.key]);
  const wrong = FIELDS.filter((f) => {
    const n = Number(shown(f));
    return shown(f).trim() === '' || !Number.isFinite(n) || n < f.min || n > f.max || (f.key === 'max_orders_a_day' && !Number.isInteger(n));
  }).map((f) => f.key);

  const save = useMutation({
    mutationFn: () => {
      const next: Partial<SimSettings> = { ...switches };
      for (const f of FIELDS) {
        if (typed[f.key] !== undefined) next[f.key] = f.percent ? Number(typed[f.key]) / 100 : Number(typed[f.key]);
      }
      return changeSimAccount(next);
    },
    onSuccess: (answer) => {
      queryClient.setQueryData(queryKeys.simAccount.snapshot(), answer);
      onClose();
    },
  });
  const close = useMutation({
    mutationFn: closeSimAccount,
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: queryKeys.simAccount.all });
      onClose();
    },
  });
  const download = useMutation({ mutationFn: async (what: SimExport) => downloadText(`sim-account-${what}.csv`, await exportSimAccount(what), 'text/csv') });
  const failed = save.error ?? close.error ?? download.error;

  return (
    <>
      <ModalShell
        labelId={`${id}-title`}
        title={t('simAccount.settings.title')}
        subtitle={t('simAccount.settings.subtitle')}
        onClose={onClose}
        closeDisabled={save.isPending}
        covered={closing}
        footer={(
          <div className="flex justify-end gap-2">
            <HeaderButton onClick={onClose} disabled={save.isPending}>{t('common.cancel')}</HeaderButton>
            <HeaderButton variant="primary" onClick={() => save.mutate()} disabled={save.isPending || wrong.length > 0}>{t('common.save')}</HeaderButton>
          </div>
        )}
      >
        {(['auto_run', 'auto_approve'] as const).map((key) => (
          <div key={key} className="sim-setting">
            <div>
              <span className="sim-setting-name">{t(`simAccount.settings.${key}`)}</span>
              <p id={`${id}-${key}`} className="sim-setting-desc">{t(`simAccount.settings.${key}Desc`)}</p>
            </div>
            <ToggleSwitch
              checked={switches[key] ?? settings[key]}
              onChange={() => setSwitches({ ...switches, [key]: !(switches[key] ?? settings[key]) })}
              ariaLabel={t(`simAccount.settings.${key}`)}
              ariaDescribedBy={`${id}-${key}`}
            />
          </div>
        ))}
        {FIELDS.map((f) => (
          <div key={f.key} className="sim-setting">
            <label htmlFor={`${id}-${f.key}`} className="sim-setting-name">{t(`simAccount.settings.${f.key}`)}</label>
            <span className="sim-setting-field">
              <Input
                id={`${id}-${f.key}`}
                className="h-8 text-right tabular-nums"
                inputMode="decimal"
                value={shown(f)}
                aria-invalid={wrong.includes(f.key)}
                onChange={(e) => setTyped({ ...typed, [f.key]: e.target.value })}
              />
              <span>{f.percent ? '%' : t(`simAccount.settings.unit.${f.key}`)}</span>
            </span>
          </div>
        ))}
        <div className="sim-setting">
          <span className="sim-setting-name">{t('simAccount.settings.export')}</span>
          <span className="flex flex-wrap gap-2">
            {EXPORTS.map((what) => (
              <HeaderButton key={what} onClick={() => download.mutate(what)} disabled={download.isPending}>{t(`simAccount.settings.exports.${what}`)}</HeaderButton>
            ))}
          </span>
        </div>
        <div className="sim-setting">
          <div>
            <span className="sim-setting-name">{t('simAccount.settings.close')}</span>
            <p className="sim-setting-desc">{t('simAccount.settings.closeDesc')}</p>
          </div>
          <HeaderButton onClick={() => setClosing(true)} disabled={close.isPending}>{t('simAccount.settings.closeAction')}</HeaderButton>
        </div>
        <FieldError error={failed ? { message: apiErrorDetailMessage(failed) || t('simAccount.failed') } : undefined} />
      </ModalShell>
      <ConfirmDialog
        open={closing}
        title={t('simAccount.settings.close')}
        message={t('simAccount.settings.closeConfirm')}
        confirmLabel={t('simAccount.settings.closeAction')}
        onConfirm={() => { setClosing(false); close.mutate(); }}
        onOpenChange={setClosing}
      />
    </>
  );
}
