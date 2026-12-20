import { useQuery } from '@tanstack/react-query';
import { Bell } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router';
import { queryKeys } from '@/lib/queryKeys';
import { getResearchAlerts } from '../../utils/api/companyResearch';

/** Home's reminders from the daily filing watch: each research with a new
 *  10-K or 10-Q since its cutoff, opening that research, whose card offers
 *  the review with new data. */
export default function FilingAlerts() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { data } = useQuery({ queryKey: queryKeys.companyResearch.alerts, queryFn: getResearchAlerts, staleTime: 5 * 60_000 });
  if (!data?.length) return null;
  return (
    <div className="mt-3" data-testid="filing-alerts">
      <p className="flex items-center gap-1.5 text-xs font-medium text-(--color-text-secondary)">
        <Bell className="size-3.5" aria-hidden />{t('companyResearch.updates.homeTitle')}
      </p>
      <ul className="mt-1 space-y-0.5">
        {data.slice(0, 5).map(alert => (
          <li key={alert.thread_id}>
            <button
              type="button"
              className="w-full truncate rounded-md px-1.5 py-1 text-left text-sm text-(--color-text-primary) hover:bg-foreground/5"
              onClick={() => navigate(`/chat/t/${alert.thread_id}`, { state: { workspaceId: alert.workspace_id } })}
            >
              {t('companyResearch.updates.homeItem', {
                title: alert.title,
                list: alert.filings.filter(f => alert.new.includes(f.accession)).map(f => `${f.form} ${f.report_date ?? ''}`.trim()).join('、'),
              })}
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
