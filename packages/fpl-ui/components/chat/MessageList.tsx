'use client';

/**
 * MessageList — renders the conversation history.
 *
 * Rendering rules (FINAL_RESPONSE_CONTRACT.md + captaincy surface update):
 *   - Structured FPL turns render one integrated answer surface: final_text is
 *     the verdict band and the structured view is the data section beneath it.
 *     The card component's outer chrome is flattened so this never becomes a
 *     bubble wrapped around a second box.
 *   - Structured WC turns retain their existing card-only presentation. Some
 *     WC cards already carry final_text as their own summary.
 *   - Text-only turns render final_text in a bubble as before.
 *   - Show a visible origin badge for assistant turns in both shapes.
 */
import { Fragment, useEffect, useRef } from 'react';
import type { AskResponse, Outcome, Suggestion } from '@/lib/types';
import {
  WIZARD_ARMING_INTENTS,
  isLeaguePickSuggestion,
  isEoSwitchSuggestion,
  isPlanOptionSuggestion,
  isRewriteSuggestion,
} from '@/lib/wizard-arming';
import type { WcAskResponse } from '@/lib/wc-types';
import { selectIntentView, type IntentView } from '@/lib/intent-renderer';
import { selectWcIntentView } from '@/lib/wc-intent-renderer';
import IntentRenderer from './IntentRenderer';
import PlayerConclusions from '@/components/intents/PlayerConclusions';
import WebSearchSources from '@/components/intents/WebSearchSources';
import TableConclusions, { tableConclusionRows } from '@/components/intents/TableConclusions';
import WcIntentRenderer from '@/components/wc/WcIntentRenderer';
import SuggestionChips, {
  PlayerPickChips,
  type CompareWizardState,
  type PlayerPickWizardState,
} from './SuggestionChips';
import ShareActions from '@/components/share/ShareActions';
import EvidenceBoundary from '@/components/intelligence/EvidenceBoundary';
import EvidenceList from '@/components/intelligence/EvidenceList';
import MarkdownLite from '@/components/MarkdownLite';
import { useT } from '@/lib/i18n/LocaleProvider';
import LoadingWord from './LoadingWord';

export interface Message {
  id: string;
  role: 'user' | 'assistant';
  text: string;
  outcome?: Outcome;
  llmUsed?: boolean;
  degraded?: boolean;
  isError?: boolean;
  /** Full backend response — populated on successful assistant turns.
   *  Used by IntentRenderer to select and supply the structured component. */
  response?: AskResponse;
  /** World Cup backend response — populated on successful WcChatShell turns.
   *  Used by WcIntentRenderer to select and supply the structured card. */
  wcResponse?: WcAskResponse;
  /** How many times a tap has replaced this message's card in place. */
  cardEdits?: number;
}

import TeamChip from './TeamChip';
import { TeamAxisProvider } from '@/lib/card-view';
import type { TeamChipMeta } from '@/lib/types';

interface Props {
  messages: Message[];
  loading: boolean;
  /** Called with a message id when its "Seguir conversación" button is tapped. */
  onFollowUp?: (messageId: string) => void;
  /** Id of the message currently armed for follow-up, if any. */
  followUpArmedFor?: string | null;
  /** Guided Comparison wizard state — non-null while a compare wizard is armed.
   *  Chips render ONLY under the latest top-level assistant bubble. */
  compareWizard?: CompareWizardState | null;
  /** Called with the complete stable-id player suggestion. */
  onSuggestionPick?: (sendText: string) => void;
  /** Single-tap player disambiguation wizard state (player_snapshot intent). */
  playerPickWizard?: PlayerPickWizardState | null;
  /** Called with a tapped chip's send_text. */
  onPlayerPick?: (suggestion: Suggestion) => void;
  onOpenTeam?: (chip: TeamChipMeta) => Promise<void>;
  /** A "computing" EO answer being polled for: the message it belongs to (see lib/use-eo-poll.ts). */
  pendingEo?: { messageId: string; tool: string; etaS: number; timedOut: boolean } | null;
  /** «Reintentar» after the poll gave up. */
  onRetryEo?: () => void;
}

export default function MessageList({
  messages,
  loading,
  onFollowUp,
  followUpArmedFor,
  compareWizard,
  onSuggestionPick,
  playerPickWizard,
  onPlayerPick,
  onOpenTeam,
  pendingEo,
  onRetryEo,
}: Props) {
  const t = useT();
  const listRef = useRef<HTMLDivElement>(null);
  const shareQuestionByAssistantId = assistantShareQuestionMap(messages);

  const cardEdits = messages.reduce((sum, m) => sum + (m.cardEdits ?? 0), 0);
  const seenCardEdits = useRef(cardEdits);

  useEffect(() => {
    const list = listRef.current;
    if (!list) return;
    // A card edited in place must not move the conversation.
    if (seenCardEdits.current !== cardEdits) {
      seenCardEdits.current = cardEdits;
      return;
    }

    // Keep autoscroll scoped to the conversation viewport. scrollIntoView()
    // also scrolls overflow-hidden ancestors, which can move the SwipePager
    // itself upward when a tall card arrives.
    if (typeof list.scrollTo === 'function') {
      list.scrollTo({ top: list.scrollHeight, behavior: 'smooth' });
    } else {
      // jsdom and older browser shims may not expose scrollTo().
      list.scrollTop = list.scrollHeight;
    }
  }, [messages, loading, cardEdits]);

  const lastId = messages[messages.length - 1]?.id;

  return (
    <div ref={listRef} data-testid="conversation-scroll" className="flex-1 min-w-0 overflow-y-auto px-4 py-4 space-y-3">
      {messages.map((msg) => (
        <Fragment key={msg.id}>
          <TeamAxisProvider>
          <MessageBubble
            message={msg}
            shareQuestion={shareQuestionByAssistantId[msg.id] ?? null}
            isLast={msg.id === lastId}
            armed={followUpArmedFor === msg.id}
            onFollowUp={onFollowUp}
            compareWizard={compareWizard}
            onSuggestionPick={onSuggestionPick}
            playerPickWizard={playerPickWizard}
            onPlayerPick={onPlayerPick}
            onOpenTeam={onOpenTeam}
          />
          </TeamAxisProvider>
          {pendingEo != null && pendingEo.messageId === msg.id && (
            <div className="flex justify-start" data-testid="eo-pending">
              {pendingEo.timedOut ? (
                <button
                  type="button"
                  onClick={onRetryEo}
                  className="rounded-full border border-bf-turquoise/60 px-3 py-1 text-sm text-bf-turquoise hover:bg-white/5"
                >
                  {t('eo.retry')}
                </button>
              ) : (
                <span role="status" className="text-bf-turquoise text-sm animate-pulse">
                  {t(pendingEo.tool === 'get_league_eo' ? 'eo.pending.league' : 'eo.pending.near', { s: pendingEo.etaS })}
                </span>
              )}
            </div>
          )}
        </Fragment>
      ))}
      {loading && (
        <div className="flex justify-start">
          <div className="bg-white/5 border border-white/10 rounded-[14px] rounded-tl px-4 py-3 max-w-prose">
            <LoadingWord />
          </div>
        </div>
      )}
      <div />
    </div>
  );
}

interface MessageBubbleProps {
  message: Message;
  shareQuestion: string | null;
  isLast: boolean;
  armed: boolean;
  onFollowUp?: (messageId: string) => void;
  compareWizard?: CompareWizardState | null;
  onSuggestionPick?: (sendText: string) => void;
  playerPickWizard?: PlayerPickWizardState | null;
  onPlayerPick?: (suggestion: Suggestion) => void;
  onOpenTeam?: (chip: TeamChipMeta) => Promise<void>;
}

/**
 * True when final_text is a rendered table rather than judgement.
 *
 * Some backend turns still put the ranking itself in final_text as an ASCII or
 * markdown table (see the orchestrator rank-card fixture). Showing that above
 * the styled card restores the exact duplication the card was built to remove
 * — the complaint that produced the card-only rule in the first place. Prose
 * that interprets the rows is welcome; a second copy of the rows is not.
 */
export function looksLikeRenderedTable(text: string): boolean {
  const lines = text.split('\n').map((line) => line.trim()).filter(Boolean);
  const pipeRows = lines.filter((line) => (line.match(/\|/g)?.length ?? 0) >= 2);
  // The rule row may carry alignment colons: |:---|---:|:---:|
  const hasRule = lines.some((line) => /^[|:\s]*-{3,}[-:|\s]*$/.test(line));
  return pipeRows.length >= 2 && hasRule;
}

/** Views whose card IS a table: any deterministic text above them is the rows again (or a bare title). */
const TABLE_VIEWS: ReadonlySet<IntentView> = new Set<IntentView>([
  'resource_ranking',
  'resource_injuries',
  'ranking',
  'differential',
  'fixture_run',
]);

/**
 * True when final_text sits above a TABLE card and the model did not write it.
 *
 * Slash (`/clasificacion`, `/diferenciales`, `/calendarios`) and `@resource` turns never reach
 * the orchestrator, so `synthesis_turn` arrives null — not false — and the API does not expose
 * the harness `kind`. What it does expose is `llm_used`, which the backend sets true only when
 * the served text is the model's own. So: table view + no synthesis verdict + llm_used false.
 * Orchestrator turns (synthesis_turn true/false) and non-table cards (/comparar, /capitan,
 * /transferencia, /chips) never match.
 */
export function isDeterministicTableText(response: AskResponse | undefined): boolean {
  if (response == null) return false;
  const view = selectIntentView(response);
  return view != null && TABLE_VIEWS.has(view) && response.synthesis_turn == null && response.llm_used === false;
}

function MessageBubble({ message, shareQuestion, isLast, armed, onFollowUp, compareWizard, onSuggestionPick, playerPickWizard, onPlayerPick, onOpenTeam }: MessageBubbleProps) {
  const t = useT();
  const isUser = message.role === 'user';
  const showOriginBadge = !isUser && !message.isError && (message.response != null || message.wcResponse != null);
  // A club card has nothing a follow-up session can be seeded with.
  const isTeamCard = ['team_card', 'team_shot_map'].includes(message.response?.intent ?? '');
  const showFollowUp = !isUser && !message.isError && isLast && onFollowUp != null && !isTeamCard;
  const teamChip =
    !isUser && !message.isError && onOpenTeam != null && message.response?.team_chip != null ? (
      <TeamChip chip={message.response.team_chip} onOpen={onOpenTeam} />
    ) : null;
  // A compare-clarification turn is identified by ITS OWN response carrying
  // suggestions — a permanent property of this message, unlike `compareWizard`
  // (transient global state that clears once the user finishes the wizard).
  // The backend's raw clarification text (English, redundant with the wizard's
  // own Spanish copy) must stay hidden for this turn FOREVER, not just while
  // the wizard is still active — otherwise it reappears the moment the wizard
  // completes and `compareWizard` resets to null.
  const responseSuggestions = message.response?.suggestions;
  const hasSuggestions =
    !isUser &&
    !message.isError &&
    (responseSuggestions?.length ?? 0) > 0 &&
    (
      !WIZARD_ARMING_INTENTS.has(message.response?.intent ?? '') ||
      responseSuggestions!.every((suggestion) => suggestion.player_id != null || isRewriteSuggestion(suggestion))
    );
  // Which question this turn asked, for the superseded (non-interactive)
  // fallback copy below. A pick-one turn asks the user to identify ONE player
  // — either a snapshot disambiguation or a slash prompt whose player name was
  // ambiguous (prompt_rewrite chips); only the two-step compare wizard asks
  // for a first player. Keyed off the chips themselves rather than the intent,
  // because prompt_rewrite chips arrive on a compare_players turn.
  const isPickOneTurn =
    WIZARD_ARMING_INTENTS.has(message.response?.intent ?? '') ||
    (responseSuggestions ?? []).some(isRewriteSuggestion);
  // A "which league?" turn asks for one of the user's leagues, not a player.
  const isLeaguePickTurn = (responseSuggestions ?? []).some(isLeaguePickSuggestion);
  // A plan_to_sign turn offers plan choices (move count, other options), not players.
  const isPlanTurn = (responseSuggestions ?? []).some(isPlanOptionSuggestion);
  const isEoSwitchTurn = (responseSuggestions ?? []).some(isEoSwitchSuggestion);
  // Guided Comparison chips: only under the LATEST top-level assistant bubble
  // (never historical turns, never sub-responses) while a wizard is armed.
  const showWizard = hasSuggestions && isLast && compareWizard != null && onSuggestionPick != null;
  // Single-tap player disambiguation chips — mutually exclusive with
  // showWizard in practice (ChatShell only arms one wizard per intent), but
  // each derived independently here so the two chip sets never depend on
  // each other's state.
  const showPlayerPickWizard =
    hasSuggestions && isLast && playerPickWizard != null && onPlayerPick != null;
  // Only prose earns the verdict band.
  //
  // Structured captaincy turns still set final_text to a deterministic render
  // of the same tool output the card shows — verified against the live backend
  // — so showing it here prints the answer twice, which is the complaint the
  // card-only rule was introduced for. synthesis_turn is the backend's own
  // answer to "did the model write this?", so we ask instead of sniffing the
  // text. Older payloads omit the field; those keep the previous behaviour.
  //
  // A final_text that is itself a table would duplicate the rows the same way.
  //
  // multi_intent is deliberately excluded. Its final_text summarises several
  // answers at once, so "veredicto" is the wrong frame for it, and each child
  // already renders its own text. Giving that shape a band is a separate
  // design question from the single-answer surface this change is about.
  const showVerdict =
    message.text.trim().length > 0 &&
    message.response?.intent !== 'multi_intent' &&
    !isTeamCard && // its final_text is the club's name, which heads the card
    message.response?.synthesis_turn !== false &&
    // A query card carries the answer itself; its final_text is the same reading for text-only clients.
    !(message.response != null && selectIntentView(message.response) === 'query') &&
    !isDeterministicTableText(message.response) &&
    !looksLikeRenderedTable(message.text);
  // Structured FPL turn → combine the model's verdict and the deterministic
  // view in one surface. The old card-only branch silently discarded
  // final_text, which removed the judgement needed to interpret a ranking.
  // Player card verdict: 0-3 structured conclusions the card doesn't show, on
  // both paths (deterministic and LLM). The model's prose, if any, follows.
  const conclusions =
    message.response?.intent === 'player_snapshot'
      ? (message.response.player_snapshot?.conclusions ?? [])
      : [];
  // Table card verdict: 0-3 conclusions ABOUT the table (never its rows). Only the lines this
  // UI can word count, so a payload of unknown keys leaves no empty band behind.
  const showTableConclusions = tableConclusionRows(message.response?.table_conclusions, t).length > 0;
  const showConclusions = conclusions.length > 0 || showTableConclusions;
  const hasFplCard =
    !isUser &&
    !message.isError &&
    message.response != null &&
    selectIntentView(message.response) != null;
  const hasWcCard =
    !isUser &&
    !message.isError &&
    message.wcResponse != null &&
    selectWcIntentView(message.wcResponse) != null;

  if (hasFplCard) {
    return (
      <div className="flex justify-start">
        <div className="chat-answer w-full max-w-prose">
          <div
            role="region"
            aria-label={t('msg.structuredAnswer')}
            className={`relative overflow-hidden rounded-card border ${originOutlineClass(message)} bg-gradient-to-br from-bf-surface/70 to-bf-surface/55 text-sm shadow-card`}
          >
            {(showVerdict || showConclusions) && (
              <section
                aria-label={t('msg.verdict')}
                className="relative z-10 border-b border-white/10 bg-black/10 px-4 py-3 text-bf-text"
              >
                <span className="mb-1.5 block text-[10px] font-extrabold uppercase tracking-[0.12em] text-bf-turquoise">
                  {t('msg.verdict')}
                </span>
                {conclusions.length > 0 && <PlayerConclusions conclusions={conclusions} newsLabel={message.response?.player_snapshot?.news_label} />}
                {showTableConclusions && <TableConclusions conclusions={message.response!.table_conclusions} />}
                {showVerdict && (
                  <MarkdownLite
                    text={message.text}
                    className={`chat-prose text-sm${showConclusions ? ' mt-3 border-t border-white/10 pt-2.5' : ''}`}
                  />
                )}
              </section>
            )}

            {/* Intent cards own their internal headers, rows and responsive
                layout. Remove only their outer shell so those become sections
                of this surface instead of a second, nested card. */}
            <section
              aria-label={t('msg.recommendationData')}
              className="[&>div]:!mt-0 [&>div]:!rounded-none [&>div]:!border-0 [&>div]:!shadow-none [&>div]:!from-transparent [&>div]:!to-transparent"
            >
              <IntentRenderer response={message.response!} />
            </section>
            {message.response!.web_search != null && selectIntentView(message.response!) !== 'web_search' && (
              <WebSearchSources results={message.response!.web_search.results} />
            )}
          </div>

          {message.response!.intent !== 'multi_intent' && (
            <EvidenceBoundary>
              <EvidenceList evidence={message.response!.evidence} />
            </EvidenceBoundary>
          )}
          {shareQuestion != null && (
            <ShareActions question={shareQuestion} response={message.response!} />
          )}
          {showOriginBadge && <OriginBadges message={message} />}
          {showWizard && <SuggestionChips wizard={compareWizard!} onPick={onSuggestionPick!} />}
          {showPlayerPickWizard && <PlayerPickChips wizard={playerPickWizard!} onPick={onPlayerPick!} />}
          {teamChip}
          {showFollowUp && <FollowUpButton armed={armed} onClick={() => onFollowUp!(message.id)} />}
        </div>
      </div>
    );
  }

  if (hasWcCard) {
    return (
      <div className="flex justify-start">
        <div className="chat-answer max-w-prose w-full [&>:first-child]:mt-0">
          <WcIntentRenderer response={message.wcResponse!} />
          {showOriginBadge && <OriginBadges message={message} />}
          {showWizard && <SuggestionChips wizard={compareWizard!} onPick={onSuggestionPick!} />}
          {showPlayerPickWizard && <PlayerPickChips wizard={playerPickWizard!} onPick={onPlayerPick!} />}
          {showFollowUp && <FollowUpButton armed={armed} onClick={() => onFollowUp!(message.id)} />}
        </div>
      </div>
    );
  }

  return (
    <div className={`chat-message flex ${isUser ? 'justify-end' : 'justify-start'}`}>
      <div
        className={`max-w-prose px-4 py-3 ${
          isUser
            ? 'bg-bf-coral text-white hc:text-bf-ink rounded-[14px] rounded-br'
            : message.isError
              ? 'bg-bf-coral/10 border border-bf-coral/40 text-bf-coral rounded-[14px] rounded-tl'
              : `bg-white/5 border ${originOutlineClass(message)} text-bf-text rounded-[14px] rounded-tl`
        }`}
      >
        {/* A compare-clarification turn's bubble content is owned by the
            wizard's own Spanish copy — not the backend's generic/English
            clarification text — for the LIFE of this message, not just while
            the wizard is still the active one. Live chips while active;
            once superseded (wizard finished or a newer turn arrived), fall
            back to a static, non-interactive line so the turn still reads
            sensibly in history without the English text reappearing. */}
        {!hasSuggestions &&
          (isUser || message.isError ? (
            // User prompts and error strings render verbatim (a user's literal
            // asterisks/dashes must not become bold/bullets).
            <p className="text-sm whitespace-pre-wrap">{message.text}</p>
          ) : (
            // Assistant prose (orchestrator synthesis, tool narration) renders
            // as minimal markdown so open-ended answers read with hierarchy
            // instead of a flat/raw text wall.
            <MarkdownLite text={message.text} className="text-sm" />
          ))}
        {hasSuggestions && !showWizard && !showPlayerPickWizard && (
          <p className="text-sm font-semibold text-bf-text/90">
            {isLeaguePickTurn ? t('wizard.pickLeague') : isEoSwitchTurn ? t('wizard.pickEo') : isPlanTurn ? t('wizard.pickPlan') : isPickOneTurn ? t('wizard.pickOne') : t('wizard.compareStep1')}
          </p>
        )}

        {!isUser && !message.isError && message.response?.intent !== 'multi_intent' && (
          <EvidenceBoundary>
            <EvidenceList evidence={message.response?.evidence} />
          </EvidenceBoundary>
        )}

        {showOriginBadge && <OriginBadges message={message} />}
        {showWizard && <SuggestionChips wizard={compareWizard!} onPick={onSuggestionPick!} />}
        {showPlayerPickWizard && <PlayerPickChips wizard={playerPickWizard!} onPick={onPlayerPick!} />}
        {teamChip}
        {showFollowUp && <FollowUpButton armed={armed} onClick={() => onFollowUp!(message.id)} />}
      </div>
    </div>
  );
}

export function assistantShareQuestionMap(messages: Message[]): Record<string, string> {
  const map: Record<string, string> = {};
  let latestUserQuestion = '';

  let previousRole: Message['role'] | null = null;

  for (const msg of messages) {
    const asked = previousRole === 'user';
    previousRole = msg.role;
    if (msg.role === 'user') {
      latestUserQuestion = msg.text.trim();
      continue;
    }
    // A team card is shareable with its own question only. One opened by a tap follows another answer, so it
    // has none ('' = share without a question line), and must not borrow the earlier one.
    if (msg.response?.intent === 'team_card') {
      map[msg.id] = asked ? latestUserQuestion : '';
    } else if (latestUserQuestion) {
      map[msg.id] = latestUserQuestion;
    }
  }

  return map;
}

function FollowUpButton({ armed, onClick }: { armed: boolean; onClick: () => void }) {
  const t = useT();
  return (
    <button
      onClick={onClick}
      className={`mt-3 inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-medium transition-colors ${
        armed
          ? 'border-bf-turquoise/60 bg-bf-turquoise/10 text-bf-turquoise'
          : 'border-white/10 text-bf-gray hover:text-bf-text hover:border-white/20'
      }`}
    >
      {armed ? t('msg.followUpOn') : t('msg.followUp')}
    </button>
  );
}

/**
 * Outline colour of an assistant answer surface: a quiet origin cue that
 * replaced the «IA activa» / «Determinístico» pill. Turquoise when the model
 * wrote the answer, BF gold when it was deterministic. Web-search and World
 * Cup turns keep their own pills and the neutral outline.
 */
export function originOutlineClass(message: Message): string {
  if (message.wcResponse != null || message.response == null || message.response.web_search != null) {
    return 'border-white/10';
  }
  return message.llmUsed ? 'border-bf-turquoise/25' : 'border-bf-gold/25';
}

function OriginBadges({ message }: { message: Message }) {
  const t = useT();
  // World Cup turns: llm_used is true on nearly every turn (the LLM always
  // phrases final_text, even when 100% tool-grounded), so it isn't a useful
  // origin signal here. Use `grounded` instead — whether a real tool call
  // backed this answer ("Datos verificados") vs an ungrounded LLM reply
  // ("Sin datos del torneo", e.g. a "no tengo datos" refusal).
  let originBadgeLabel: string | null = null;
  let originBadgeClassName = '';
  if (message.wcResponse?.source === 'web_search') {
    // Unverified external synthesis — NEVER "Datos verificados". Cyan matches
    // the WcWebSearchCard accent (the system's web/search color).
    originBadgeLabel = t('msg.badge.webAi');
    originBadgeClassName = 'border-bf-cyan/40 bg-bf-cyan/10 text-bf-cyan';
  } else if (message.wcResponse != null) {
    const grounded = message.wcResponse.grounded ?? false;
    originBadgeLabel = grounded ? t('msg.badge.verified') : t('msg.badge.noTournament');
    originBadgeClassName = grounded
      ? 'border-bf-turquoise/40 bg-bf-turquoise/10 text-bf-turquoise'
      : 'border-bf-gold/40 bg-bf-gold/10 text-bf-gold';
  } else if (message.response?.web_search != null) {
    // Unverified external synthesis — same cyan accent as WebSearchCard.
    originBadgeLabel = t('msg.badge.webAi');
    originBadgeClassName = 'border-bf-cyan/40 bg-bf-cyan/10 text-bf-cyan';
  }
  // Plain FPL turns carry no pill: model vs deterministic is the outline colour
  // of the answer surface instead (originOutlineClass).
  if (originBadgeLabel == null && !message.degraded) return null;

  return (
    <div className="mt-3 flex items-center gap-2">
      {originBadgeLabel != null && (
        <span
          className={`inline-flex items-center rounded-full border px-2 py-1 text-[11px] font-medium uppercase tracking-[0.12em] ${originBadgeClassName}`}
        >
          {originBadgeLabel}
        </span>
      )}
      {/* Degraded notice — shown when LLM was attempted but provider failed (Phase 2.6b) */}
      {message.degraded && (
        <span className="inline-flex items-center rounded-full border border-bf-coral-soft/40 bg-bf-coral-soft/10 px-2 py-1 text-[11px] font-medium text-bf-coral-soft">
          {t('msg.providerDown')}
        </span>
      )}
    </div>
  );
}
