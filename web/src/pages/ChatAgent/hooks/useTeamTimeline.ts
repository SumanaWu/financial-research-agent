import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { queryKeys } from '@/lib/queryKeys';
import { answerTeamQuestion, getTeamTimeline, type TeamTimelineData } from '../utils/api/team';
import { isValidUuid } from '../utils/uuid';

const WORKING_MS = 4000;

/**
 * The thread's collaboration timeline. Read again every few seconds while its
 * agents work, since a question is the server's to know first; at rest it is
 * read once, and again after an answer.
 */
export function useTeamTimeline(threadId: string | null | undefined, { active = true, working = false } = {}): TeamTimelineData | null {
  const enabled = active && !!threadId && isValidUuid(threadId);
  const { data } = useQuery({
    queryKey: queryKeys.threads.team(threadId ?? ''),
    queryFn: () => getTeamTimeline(threadId!),
    enabled,
    // `working` ends with the turn, and the last answers land just before it.
    refetchInterval: (query) => (working || query.state.data?.waiting_for_user ? WORKING_MS : false),
    staleTime: WORKING_MS,
  });
  return data ?? null;
}

export function useAnswerTeamQuestion(threadId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ id, answer }: { id: string; answer: string }) => answerTeamQuestion(threadId, id, answer),
    onSettled: () => client.invalidateQueries({ queryKey: queryKeys.threads.team(threadId) }),
  });
}
