import { useQuery } from '@tanstack/react-query';
import { queryKeys } from '@/lib/queryKeys';

/** Whether the user has a simulated account open; `undefined` until answered. */
export function useSimAccountOpen(): boolean | undefined {
  const { data } = useQuery({
    queryKey: queryKeys.simAccount.status(),
    // Imported when the query runs: this hook loads with the app shell.
    queryFn: () => import('@/pages/SimAccount/utils/api').then((api) => api.getSimAccountStatus()),
    staleTime: 5 * 60_000,
  });
  return data?.open;
}
