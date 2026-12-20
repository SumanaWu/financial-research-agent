import React from 'react';
import { describe, it, expect, vi } from 'vitest';
import '@testing-library/jest-dom';
import { renderWithProviders } from '@/test/utils';
import MessageList from '../MessageList';
import type { MessageRecord } from '../messageList/types';

vi.mock('@/lib/framer', async () => {
  const ReactActual = await vi.importActual<typeof import('react')>('react');
  const FRAMER_ONLY_PROPS = new Set([
    'initial', 'animate', 'exit', 'transition', 'variants',
    'whileHover', 'whileTap', 'whileInView', 'layout', 'layoutId',
    'onAnimationComplete', 'onAnimationStart',
  ]);
  const createEl = ReactActual.createElement as (type: unknown, props?: unknown, ...children: unknown[]) => React.ReactElement;
  const make = (Comp: React.ElementType | string) =>
    function MotionStub({ children, ...props }: { children?: React.ReactNode } & Record<string, unknown>) {
      const domProps: Record<string, unknown> = {};
      for (const [k, v] of Object.entries(props)) {
        if (!FRAMER_ONLY_PROPS.has(k)) domProps[k] = v;
      }
      return createEl(Comp, domProps, children);
    };
  return {
    motion: new Proxy({} as Record<string, unknown>, {
      get: (_t, key: string) => (key === 'create' ? make : make(key)),
    }),
    AnimatePresence: ({ children }: { children?: React.ReactNode }) =>
      ReactActual.createElement(ReactActual.Fragment, null, children),
    animate: () => ({ stop: () => {} }),
  };
});

vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

vi.mock('../Markdown', () => ({
  default: ({ content }: { content: string }) => <div data-testid="markdown-content">{content}</div>,
}));

vi.mock('@/hooks/useUser', () => ({ useUser: () => ({ user: null }) }));

vi.mock('@/contexts/ThemeContext', () => ({
  useTheme: () => ({ theme: 'light', setTheme: () => {} }),
}));

const api = vi.hoisted(() => ({ replayThreadHistory: vi.fn() }));

vi.mock('../../utils/api', () => ({
  replayThreadHistory: api.replayThreadHistory,
}));

type Msg = Record<string, unknown>;

const assistant = (id: string, overrides: Msg = {}): Msg => ({
  id,
  role: 'assistant',
  content: '',
  contentType: 'text',
  timestamp: new Date(),
  isStreaming: false,
  contentSegments: [],
  reasoningProcesses: {},
  toolCallProcesses: {},
  ...overrides,
});

const userMsg = (id: string, content: string): Msg => ({
  id, role: 'user', content, contentType: 'text', timestamp: new Date(), isStreaming: false,
});

const bubble = (container: HTMLElement, id: string) =>
  container.querySelector(`[data-message-id="${id}"]`);

describe('MessageList — the block anchored after the first turn', () => {
  const text = (content: string) => ({ contentSegments: [{ type: 'text', content, order: 0 }], content });
  const order = (container: HTMLElement) =>
    Array.from(container.querySelectorAll('[data-message-id], [data-testid="card"]')).map(
      (el) => el.getAttribute('data-message-id') ?? 'card',
    );

  it('sits after the turn that started the research, above every later turn', () => {
    const messages = [
      userMsg('u-0', 'Research AAPL'),
      assistant('a-0', text('Started.')),
      userMsg('u-1', 'What about margins?'),
      assistant('a-1', text('Margins rose.')),
      userMsg('u-2', 'Write a memo'),
      assistant('a-2', text('Memo written.')),
    ];
    const { container } = renderWithProviders(
      <MessageList messages={messages} isLoading={false} afterFirstTurn={<div data-testid="card">card</div>} />,
    );
    expect(order(container)).toEqual(['u-0', 'a-0', 'card', 'u-1', 'a-1', 'u-2', 'a-2']);
    expect(container.querySelectorAll('[data-testid="card"]')).toHaveLength(1);
  });

  it('leads the list when the first turn is paged out', () => {
    const messages = [
      { ...userMsg('u-5', 'Later question'), turnIndex: 5 },
      assistant('a-5', { ...text('Answer.'), turnIndex: 5 }),
    ];
    const { container } = renderWithProviders(
      <MessageList messages={messages} isLoading={false} afterFirstTurn={<div data-testid="card">card</div>} />,
    );
    expect(order(container)).toEqual(['card', 'u-5', 'a-5']);
  });

  it('shows while the first turn is still starting', () => {
    const { container } = renderWithProviders(
      <MessageList messages={[]} isLoading starting afterFirstTurn={<div data-testid="card">card</div>} />,
    );
    expect(order(container)).toEqual(['card']);
  });
});
