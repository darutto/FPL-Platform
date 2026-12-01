'use client';

/**
 * chat-ask — lets a card deep inside a chat message send a question to the
 * chat without threading a callback through MessageList → IntentRenderer →
 * every card. ChatShell provides its send function; a card reads it with
 * `useChatAsk()`.
 *
 * Outside the chat (a shared answer, a test render) there is no provider and
 * `useChatAsk()` returns null: a card must then render nothing tappable.
 */
import { createContext, useContext, type ReactNode } from 'react';
import type { ComposedCardData } from './composed-card';
import type { QueryBlockV2 } from './query-v2';
import type { QueryBlock, QueryCardChange } from './types';

export type ChatAsk = (question: string) => void;

const ChatAskContext = createContext<ChatAsk | null>(null);

export function ChatAskProvider({ ask, children }: { ask: ChatAsk; children: ReactNode }) {
  return <ChatAskContext.Provider value={ask}>{children}</ChatAskContext.Provider>;
}

export function useChatAsk(): ChatAsk | null {
  return useContext(ChatAskContext);
}

/** What a query card can do in the chat. Same rule as above: no provider, nothing tappable. */
export interface QueryActions {
  /** Edit `card` in place (no chat message). Rejects when it could not: the card stays as it was. */
  edit: (card: QueryBlock, change: QueryCardChange) => Promise<void>;
  /** "Not this": put the cursor in the composer for the correction. */
  correct: () => void;
  /** Door v2: part `index` of `answer` now shows `card`. */
  updatePart?: (answer: QueryBlockV2, index: number, card: ComposedCardData) => void;
  /** Door v2: the flip set of `answer` shows page `index`. */
  showPart?: (answer: QueryBlockV2, index: number) => void;
}

const SharedImageContext = createContext(false);

/** True inside the picture a user shares, which may leave out small print meant for the app. */
export const SharedImageProvider = SharedImageContext.Provider;

export function useSharedImage(): boolean {
  return useContext(SharedImageContext);
}

const QueryActionsContext = createContext<QueryActions | null>(null);

export const QueryActionsProvider = QueryActionsContext.Provider;

export function useQueryActions(): QueryActions | null {
  return useContext(QueryActionsContext);
}
