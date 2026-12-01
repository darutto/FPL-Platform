/**
 * @jest-environment jsdom
 *
 * Door v2 in the chat: what is drawn, and what a typed follow-up really sends. The `query` blocks are
 * answer_call_v2's own on a synthetic league (fixtures written and checked by
 * fpl-grounded-assistant/tests/test_query_v2_ui_fixtures.py).
 */
import React from 'react';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import '@testing-library/jest-dom';

if (typeof Element.prototype.scrollIntoView !== 'function') {
  Element.prototype.scrollIntoView = () => {};
}
let __uuid = 0;
if (!globalThis.crypto) {
  (globalThis as unknown as { crypto: Crypto }).crypto = {} as Crypto;
}
if (typeof globalThis.crypto.randomUUID !== 'function') {
  Object.defineProperty(globalThis.crypto, 'randomUUID', {
    configurable: true,
    value: () => `test-uuid-${++__uuid}` as `${string}-${string}-${string}-${string}-${string}`,
  });
}

jest.mock('@clerk/nextjs', () => ({ useUser: () => ({ user: undefined }) }));
jest.mock('@/lib/dev-tier', () => ({ readDevTier: () => undefined }));

const ask = jest.fn();
jest.mock('@/lib/api', () => ({
  ask: (...a: unknown[]) => ask(...a),
  sessionAsk: jest.fn(),
  createSession: jest.fn(),
  clearSession: jest.fn().mockResolvedValue(undefined),
  FplApiError: class extends Error {},
}));

jest.mock('../components/chat/SwipePager', () => ({
  __esModule: true,
  default: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  PagerScreen: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
}));
jest.mock('../components/chat/TopBar', () => ({ __esModule: true, default: () => null }));
jest.mock('../components/chat/StarterPrompts', () => ({ __esModule: true, default: () => null }));
jest.mock('../components/chat/SquadContextPanel', () => ({ __esModule: true, default: () => null }));
jest.mock('../components/chat/QuotaIndicator', () => ({ __esModule: true, default: () => null }));
jest.mock('../components/chat/CommandPanel', () => ({ __esModule: true, default: () => null }));
jest.mock('../components/squad/SquadPitch', () => ({ __esModule: true, default: () => null }));
jest.mock('../components/intents/FixturesBoard', () => ({ FixturesBoard: () => null }));
jest.mock('../components/share/ShareActions', () => ({ __esModule: true, default: () => null }));

import ChatShell from '../components/chat/ChatShell';
import IntentRenderer from '../components/chat/IntentRenderer';
import { SharedImageProvider } from '../lib/chat-ask';
import type { QueryBlockV2 } from '../lib/query-v2';
import type { AskResponse } from '../lib/types';
import fixtures from './fixtures/composed/answers.json';

const blocks = fixtures as unknown as Record<string, QueryBlockV2>;
const copy = (name: string): QueryBlockV2 => JSON.parse(JSON.stringify(blocks[name]));
const FINAL_TEXT = 'Synthetic text copy of the whole answer';

const response = (query: QueryBlockV2): AskResponse =>
  ({
    final_text: FINAL_TEXT,
    outcome: 'ok',
    supported: true,
    review_passed: true,
    llm_used: false,
    intent: 'query',
    query,
  }) as unknown as AskResponse;

const sent = (call: number) => ask.mock.calls[call][0] as Record<string, unknown>;
let fetchMock: jest.Mock;

async function sendText(user: ReturnType<typeof userEvent.setup>, text: string) {
  const textbox = screen.getByRole('textbox', { name: /pregunta/i });
  await user.click(textbox);
  await user.type(textbox, text);
  await user.type(textbox, '{Enter}');
}

async function open(query: QueryBlockV2) {
  const user = userEvent.setup();
  ask.mockResolvedValue(response(query));
  render(<ChatShell />);
  await sendText(user, 'first question');
  await screen.findByTestId('query-answer-v2');
  return user;
}

async function followUp(user: ReturnType<typeof userEvent.setup>) {
  await sendText(user, 'and now at home');
  await waitFor(() => expect(ask).toHaveBeenCalledTimes(2));
  return sent(1);
}

/** The next answer of POST /card: a card no fixture part holds. */
function nextCard() {
  const card = copy('one_card').parts[0].card!;
  card.spec = { ...card.spec, synthetic_marker: 'after the tap' };
  fetchMock.mockResolvedValue({ ok: true, status: 200, json: async () => ({ card }) });
  return card;
}

beforeEach(() => {
  ask.mockReset();
  fetchMock = jest.fn();
  global.fetch = fetchMock as unknown as typeof fetch;
});

describe('what is drawn', () => {
  test('one card, and the text copy of the answer is hidden', async () => {
    await open(copy('one_card'));
    expect(screen.getAllByTestId('composed-card')).toHaveLength(1);
    expect(screen.queryByTestId('composed-flip-set')).toBeNull();
    expect(screen.queryByText(FINAL_TEXT)).toBeNull();
    expect(screen.queryByTestId('query-card')).toBeNull();
    expect(screen.queryByTestId('query-unused')).toBeNull();
  });

  test('several parts are a flip set; a part with no card says its message with its chips', async () => {
    await open(copy('mixed'));
    expect(screen.getByTestId('composed-page')).toHaveTextContent('1 / 3');
    expect(screen.getAllByTestId('composed-card')).toHaveLength(2);
    const question = screen.getByTestId('composed-question');
    expect(question).toHaveTextContent(blocks.mixed.parts[2].message!);
    for (const chip of blocks.mixed.parts[2].chips) {
      expect(within(question).getByText(chip.label)).toBeInTheDocument();
    }
    expect(screen.getByTestId('query-unused')).toHaveTextContent('Sin usar: I am fed up');
  });

  test('what was not used is one short line, never the server sentence as well', async () => {
    await open(copy('unread'));
    expect(screen.getByTestId('query-unused')).toHaveTextContent(`Sin usar: ${blocks.unread.unread.join(' · ')}`);
    expect(screen.queryByText(blocks.unread.message!)).toBeNull();
  });

  test.each(['not_supported', 'clarification'])('%s says why', async (name) => {
    await open(copy(name));
    expect(screen.getByText(blocks[name].parts[0].message!)).toBeInTheDocument();
  });

  test('an answer with no part says its message', async () => {
    await open(copy('nothing'));
    expect(screen.getByText(blocks.nothing.message!)).toBeInTheDocument();
  });

  test('an unknown state is text only', async () => {
    const user = userEvent.setup();
    ask.mockResolvedValue(response({ ...copy('one_card'), state: 'from_the_future' }));
    render(<ChatShell />);
    await sendText(user, 'q');
    expect(await screen.findByText(FINAL_TEXT)).toBeInTheDocument();
    expect(screen.queryByTestId('query-answer-v2')).toBeNull();
  });

  test('the shared picture holds the page on screen and nothing to tap', () => {
    const query = { ...copy('mixed'), visible_part: 2 };
    const { container } = render(
      <SharedImageProvider value>
        <IntentRenderer response={response(query)} />
      </SharedImageProvider>,
    );
    expect(screen.getByTestId('composed-question')).toBeInTheDocument();
    expect(screen.queryByTestId('composed-card')).toBeNull();
    expect(screen.queryByTestId('query-unused')).toBeNull();
    expect(container.querySelector('button')).toBeNull();
  });
});

describe('the typed follow-up', () => {
  test('carries the bare spec of the card on screen', async () => {
    const user = await open(copy('one_card'));
    expect(sent(0)).not.toHaveProperty('query_context');
    expect((await followUp(user)).query_context).toEqual(blocks.one_card.parts[0].card!.spec);
  });

  test('never carries parts[].spec', async () => {
    const query = copy('one_card');
    query.parts[0].spec = { synthetic_marker: 'what the door read' };
    const user = await open(query);
    const body = await followUp(user);
    expect(body.query_context).toEqual(blocks.one_card.parts[0].card!.spec);
    expect(JSON.stringify(body)).not.toContain('what the door read');
  });

  test('in a flip set, follows the page shown', async () => {
    const user = await open(copy('mixed'));
    await user.click(screen.getByRole('button', { name: 'Tarjeta siguiente' }));
    const second = blocks.mixed.parts[1].card!.spec;
    expect(second).not.toEqual(blocks.mixed.parts[0].card!.spec);
    expect((await followUp(user)).query_context).toEqual(second);
  });

  test('sends nothing when the page shown has no card, whatever the door read there', async () => {
    const query = copy('mixed');
    query.parts[2].spec = { synthetic_marker: 'what the door read' };
    const user = await open(query);
    await user.click(screen.getByRole('button', { name: 'Tarjeta siguiente' }));
    await user.click(screen.getByRole('button', { name: 'Tarjeta siguiente' }));
    expect(await followUp(user)).not.toHaveProperty('query_context');
  });

  test('after a pill, carries the new card spec, and the conversation does not move', async () => {
    const user = await open(copy('one_card'));
    const card = nextCard();
    const scrollTo = jest.fn();
    screen.getByTestId('conversation-scroll').scrollTo = scrollTo;
    const part = blocks.one_card.parts[0].card!.reading.parts[0];
    await user.click(screen.getByRole('button', { name: part.text }));
    await user.click(screen.getByRole('button', { name: part.alternatives![0].label }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    expect(scrollTo).not.toHaveBeenCalled();
    expect(ask).toHaveBeenCalledTimes(1);
    expect((await followUp(user)).query_context).toEqual(card.spec);
  });

  test('a chip on a part with no card puts its card there, and that is what follows', async () => {
    const user = await open(copy('clarification'));
    const card = nextCard();
    const chip = blocks.clarification.parts[0].chips[0];
    await user.click(screen.getByRole('button', { name: chip.label }));
    expect(await screen.findByTestId('composed-card')).toBeInTheDocument();
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ v: 1, kind: 'compose', spec: chip.spec, locale: 'es' });
    expect(screen.queryByTestId('composed-question')).toBeNull();
    expect((await followUp(user)).query_context).toEqual(card.spec);
  });

  test('two edits on two pages are both kept', async () => {
    const user = await open(copy('mixed'));
    const chips = blocks.mixed.parts[2].chips;
    const card = nextCard();
    await user.click(screen.getByRole('button', { name: 'Tarjeta siguiente' }));
    const part = blocks.mixed.parts[1].card!.reading.parts[0];
    const second = within(screen.getAllByTestId('composed-card')[1]);
    await user.click(second.getByRole('button', { name: part.text }));
    await user.click(second.getByRole('button', { name: part.alternatives![0].label }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    await user.click(screen.getByRole('button', { name: 'Tarjeta siguiente' }));
    await user.click(screen.getByRole('button', { name: chips[0].label }));
    await waitFor(() => expect(screen.getAllByTestId('composed-card')).toHaveLength(3));
    await user.click(screen.getByRole('button', { name: 'Tarjeta anterior' }));
    expect((await followUp(user)).query_context).toEqual(card.spec);
  });
});
