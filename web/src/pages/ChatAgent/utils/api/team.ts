import { api } from '@/api/client';

/** Who asked or was asked: a subagent by its task, a role, the main agent or the user. */
export interface TeamParty {
  kind: 'task' | 'role' | 'main' | 'user';
  task_id?: string;
  role?: string;
}

export interface TeamItem {
  id: string;
  kind: 'question' | 'correction' | 'dispute';
  text: string;
  /** Seconds since the epoch. */
  at: number | null;
  from?: TeamParty | null;
  to?: TeamParty | null;
  status?: 'open' | 'answered';
  assume?: string | null;
  answer?: string | null;
  answered_at?: number | null;
  answered_by?: string | null;
  for_user?: boolean;
  asker_running?: boolean;
  other?: { id: string; text: string; sources: string[] };
  told?: (TeamParty | null)[];
}

export interface TeamTimelineData {
  items: TeamItem[];
  waiting_for_user: number;
}

export interface TeamAnswerResult {
  state: 'delivered' | 'late' | 'already';
  answer?: string;
  question?: string;
  assume?: string | null;
}

/** What a thread's agents asked and told each other, oldest first. */
export async function getTeamTimeline(threadId: string): Promise<TeamTimelineData> {
  const { data } = await api.get(`/api/v1/threads/${threadId}/team`);
  return data;
}

/** Answer a question a subagent put to the user. */
export async function answerTeamQuestion(threadId: string, itemId: string, answer: string): Promise<TeamAnswerResult> {
  const { data } = await api.post(`/api/v1/threads/${threadId}/team/${itemId}/answer`, { answer });
  return data;
}
