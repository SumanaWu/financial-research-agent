import type { ReactElement } from 'react';
import { useId, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ChevronDown, MessagesSquare } from 'lucide-react';
import { Disclosure } from '@/components/ui/Disclosure';
import { Loader } from '@/components/ui/loader';
import { useLocale } from '@/hooks/useLocale';
import { clockTime } from '@/lib/format';
import { isImeComposing } from '@/lib/ime';
import { cn } from '@/lib/utils';
import { useAnswerTeamQuestion, useTeamTimeline } from '../hooks/useTeamTimeline';
import type { TeamItem, TeamParty } from '../utils/api/team';
import Markdown from './Markdown';

type OpenMember = (taskId: string) => void;

function usePartyName(): (party?: TeamParty | null) => string {
  const { t } = useTranslation();
  return (party) => {
    if (!party) return t('chat.team.teammate');
    if (party.kind === 'main') return t('chat.team.main');
    if (party.kind === 'user') return t('chat.team.you');
    return party.role || t('chat.team.teammate');
  };
}

function useWaited(): (from?: number | null, to?: number | null) => string | null {
  const { t } = useTranslation();
  return (from, to) => {
    if (!from || !to || to <= from) return null;
    const seconds = to - from;
    return seconds < 90 ? t('chat.team.seconds', { count: seconds }) : t('chat.team.minutes', { count: Math.round(seconds / 60) });
  };
}

/** A name in a line of the timeline; a subagent's opens its transcript. */
function Party({ party, onOpen }: { party?: TeamParty | null; onOpen?: OpenMember }): ReactElement {
  const { t } = useTranslation();
  const name = usePartyName()(party);
  if (party?.kind !== 'task' || !party.task_id || !onOpen) {
    return <span className="font-medium" style={{ color: 'var(--color-text-primary)' }}>{name}</span>;
  }
  const { task_id: taskId } = party;
  return (
    <button
      type="button"
      onClick={() => onOpen(taskId)}
      aria-label={t('chat.team.openMember', { name })}
      className="tap-target font-medium underline decoration-(--color-border-elevated) underline-offset-4 hover:decoration-current"
      style={{ color: 'var(--color-text-primary)' }}
    >
      {name}
    </button>
  );
}

/** One exchange: who asked whom, what came back, how long it took; or a figure that fell. */
function TeamRow({ item, onOpen }: { item: TeamItem; onOpen?: OpenMember }): ReactElement {
  const { t } = useTranslation();
  const locale = useLocale();
  const name = usePartyName();
  const waited = useWaited()(item.at, item.answered_at);
  const told = (item.told ?? []).filter(Boolean).map((p) => name(p));
  const question = item.kind === 'question';
  return (
    <li className="grid grid-cols-[3.25rem_minmax(0,1fr)] gap-x-3 py-2.5 text-sm">
      <span className="pt-px text-xs tabular-nums" style={{ color: 'var(--color-text-tertiary)' }}>
        {item.at ? clockTime(item.at * 1000, locale) : ''}
      </span>
      <div className="min-w-0 space-y-1" style={{ color: 'var(--color-text-secondary)' }}>
        <div className="flex flex-wrap items-baseline gap-x-1.5 text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
          {question ? (
            <>
              <Party party={item.from} onOpen={onOpen} />
              <span aria-hidden="true">→</span>
              <Party party={item.to} onOpen={onOpen} />
              {waited && <span>{t('chat.team.waited', { time: waited })}</span>}
              {item.status === 'open' && !item.for_user && item.asker_running && <span>{t('chat.team.waiting')}</span>}
            </>
          ) : (
            <span className="font-medium" style={{ color: 'var(--color-text-primary)' }}>
              {t(item.kind === 'correction' ? 'chat.team.correction' : 'chat.team.dispute')}
            </span>
          )}
        </div>
        {question ? (
          <>
            <p className="wrap-break-word">{item.text}</p>
            {item.answer && (
              <div className="border-l pl-3" style={{ borderColor: 'var(--color-border-elevated)' }}>
                <Markdown variant="compact" content={item.answer} className="text-sm" />
              </div>
            )}
            {item.for_user && item.status === 'open' && item.assume && (
              <p className="text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
                {t(item.asker_running ? 'chat.team.assume' : 'chat.team.assumed', { assume: item.assume })}
              </p>
            )}
          </>
        ) : (
          <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-2 gap-y-0.5">
            <dt style={{ color: 'var(--color-text-tertiary)' }}>{t('chat.team.wrong')}</dt>
            <dd className={cn('wrap-break-word', item.kind === 'correction' && 'line-through decoration-(--color-text-tertiary)')}>{item.text}</dd>
            <dt style={{ color: 'var(--color-text-tertiary)' }}>{t('chat.team.right')}</dt>
            <dd className="wrap-break-word">{item.other?.text}</dd>
          </dl>
        )}
        {told.length > 0 && (
          <p className="text-xs" style={{ color: 'var(--color-text-tertiary)' }}>{t('chat.team.toldTo', { who: [...new Set(told)].join('、') })}</p>
        )}
      </div>
    </li>
  );
}

/** Every exchange of the thread, for the Status panel and the card above the composer. */
export function TeamTimelineList({ items, onOpen }: { items: TeamItem[]; onOpen?: OpenMember }): ReactElement {
  return (
    <ul className="divide-y divide-(--color-border-muted)">
      {items.map((item) => <TeamRow key={`${item.kind}-${item.id}`} item={item} onOpen={onOpen} />)}
    </ul>
  );
}

/** A question put to the reader, answered in place. */
function AskedOfYou({ item, threadId, onLate, onOpen }: {
  item: TeamItem;
  threadId: string;
  onLate: (message: string) => void;
  onOpen?: OpenMember;
}): ReactElement {
  const { t } = useTranslation();
  const [text, setText] = useState('');
  const [note, setNote] = useState<string | null>(null);
  const send = useAnswerTeamQuestion(threadId);
  const field = useId();

  const submit = () => {
    const answer = text.trim();
    if (!answer || send.isPending) return;
    setNote(null);
    send.mutate({ id: item.id, answer }, {
      onSuccess: (result) => {
        if (result.state === 'already') return setNote(t('chat.team.already', { answer: result.answer ?? '' }));
        if (result.state === 'late') onLate(t('chat.team.lateMessage', { question: item.text, answer, assume: item.assume ?? '' }));
        setText('');
      },
      onError: () => setNote(t('chat.team.failed')),
    });
  };

  return (
    <form className="space-y-2 px-3.5 py-3" onSubmit={(e) => { e.preventDefault(); submit(); }}>
      <label htmlFor={field} className="block space-y-1">
        <span className="block text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
          <Party party={item.from} onOpen={onOpen} />{' '}{t('chat.team.asksYou')}
        </span>
        <span className="block text-sm wrap-break-word" style={{ color: 'var(--color-text-primary)' }}>{item.text}</span>
      </label>
      {item.assume && (
        <p className="text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
          {t(item.asker_running ? 'chat.team.assume' : 'chat.team.assumed', { assume: item.assume })}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <input
          id={field}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter' && isImeComposing(e)) e.preventDefault(); }}
          placeholder={t(item.asker_running ? 'chat.team.placeholder' : 'chat.team.placeholderLate')}
          className="min-w-48 flex-1 rounded-md px-3 py-1.5 text-sm"
          style={{ backgroundColor: 'var(--color-bg-input)', color: 'var(--color-text-primary)', border: '1px solid var(--color-border-input)' }}
        />
        <button
          type="submit"
          disabled={!text.trim() || send.isPending}
          className="press rounded-md px-3 py-1.5 text-sm font-medium disabled:opacity-50"
          style={{ backgroundColor: 'var(--color-btn-primary-bg)', color: 'var(--color-btn-primary-text)' }}
        >
          {send.isPending ? <Loader size={14} className="text-current" /> : t('chat.team.send')}
        </button>
      </div>
      {note && <p role="status" className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>{note}</p>}
    </form>
  );
}

/**
 * The team's card above the composer. A question put to the reader is always
 * open here; the rest of the exchanges fold behind one line while agents work,
 * and stay in the Status panel afterwards.
 */
export function TeamDock({ threadId, working, active, onLate, onOpen }: {
  threadId: string | null;
  working: boolean;
  active: boolean;
  /** An answer whose asker has ended, to send as the reader's next message. */
  onLate: (message: string) => void;
  onOpen?: OpenMember;
}): ReactElement | null {
  const { t } = useTranslation();
  const name = usePartyName();
  const [open, setOpen] = useState(false);
  const list = useId();
  const data = useTeamTimeline(threadId, { active, working });
  const items = data?.items ?? [];
  const mine = items.filter((i) => i.kind === 'question' && i.for_user && i.status === 'open');
  if (!threadId || (!mine.length && !(working && items.length))) return null;
  const last = items[items.length - 1];
  const brief = last.kind === 'question'
    ? t('chat.team.asks', { from: name(last.from), to: name(last.to) })
    : t(last.kind === 'correction' ? 'chat.team.correction' : 'chat.team.dispute');

  return (
    <section
      aria-label={t('chat.team.title')}
      className="overflow-hidden rounded-(--stack-row-radius)"
      style={{ backgroundColor: 'var(--color-bg-card)', border: '1px solid var(--color-border-default)' }}
    >
      {mine.map((item) => (
        <div key={item.id} className="border-b border-(--color-border-muted)">
          <AskedOfYou item={item} threadId={threadId} onLate={onLate} onOpen={onOpen} />
        </div>
      ))}
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        aria-controls={list}
        aria-label={t('chat.team.open')}
        className="flex w-full items-center gap-2 px-3.5 py-2 text-left text-xs hover:bg-(--color-bg-hover)"
        style={{ color: 'var(--color-text-tertiary)' }}
      >
        <MessagesSquare aria-hidden="true" className="h-3.5 w-3.5 shrink-0" />
        <span className="shrink-0 font-medium" style={{ color: 'var(--color-text-secondary)' }}>{t('chat.team.title')}</span>
        <span className="shrink-0 tabular-nums">{t('chat.team.summary', { count: items.length })}</span>
        <span className="min-w-0 flex-1 truncate">{brief}</span>
        <ChevronDown aria-hidden="true" className={cn('h-3.5 w-3.5 shrink-0 transition-transform', open && 'rotate-180')} />
      </button>
      <Disclosure open={open} id={list}>
        <div className="max-h-[40vh] overflow-y-auto border-t border-(--color-border-muted) px-3.5">
          <TeamTimelineList items={items} onOpen={onOpen} />
        </div>
      </Disclosure>
    </section>
  );
}
