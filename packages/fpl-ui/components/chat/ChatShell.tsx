'use client';

/**
 * ChatShell — responsive pager and wide workspace.
 *
 * Screens (SwipePager): Calendario · Squad pitch · Chat (home) · Quick commands.
 *
 * Chat supports:
 *   - Stateless mode (default): every question goes through POST /ask on its
 *     own, with no memory of prior turns.
 *   - Follow-up mode: tapping "Seguir conversación" on the last reply arms
 *     the NEXT message to go through POST /session/{id}/ask (creating a
 *     session on first use), so it can use pronoun resolution against that
 *     reply. Sending without arming follow-up clears any active session —
 *     each unarmed question is treated as a brand-new conversation.
 *   - Squad context: optional FPL team ID attached to every ask (Phase 2f)
 *   - SlashMenu dropdown via InputBar + SlashMenu (Phase 2g)
 *
 * squad_context passes through both ask paths unchanged.
 * The renderer path (IntentRenderer) is identical in all modes.
 *
 * Command-panel clicks and pitch "Ask AI" insert text into the InputBar
 * (no auto-send) and snap back to the chat screen.
 *
 * Auth gating deferred to Phase 3.
 */
import { useState, useCallback, useEffect, useMemo, useRef } from 'react';
import { useUser } from '@clerk/nextjs';
import { ask, sessionAsk, createSession, clearSession, eoWarm, apiErrorText, FplApiError } from '@/lib/api';
import { ChatAskProvider, QueryActionsProvider } from '@/lib/chat-ask';
import { generateId } from '@/lib/id';
import { buildSessionSeed } from '@/lib/session-seed';
import { planStateForNextTurn } from '@/lib/plan-state';
import { queryContextForNextTurn } from '@/lib/query-context';
import { isQueryV2, type QueryBlockV2 } from '@/lib/query-v2';
import type { ComposedCardData } from '@/lib/composed-card';
import { fetchQueryCard } from '@/lib/query-card';
import { fetchTeamCard, isLatestTeamCard, teamCardResponse, visibleTeamCards } from '@/lib/team-card';
import type { AskResponse, QueryBlock, QueryCardChange, SquadContext, Suggestion, TeamChipMeta } from '@/lib/types';
import {
  WIZARD_ARMING_INTENTS,
  isLeaguePickSuggestion,
  isRewriteSuggestion,
  isStableIdSuggestion,
} from '@/lib/wizard-arming';
import { QUOTA_BUCKETS, type QuotaBucket } from '@/lib/tiers';
import { readDevTier } from '@/lib/dev-tier';
import { useLocale, useT } from '@/lib/i18n/LocaleProvider';
import { translate } from '@/lib/i18n/dictionary';
import MessageList, { type Message } from './MessageList';
import { type CompareWizardState, type PlayerPickWizardState } from './SuggestionChips';
import InputBar, { type InsertRequest } from './InputBar';
import StarterPrompts from './StarterPrompts';
import SquadContextPanel from './SquadContextPanel';
import QuotaIndicator from './QuotaIndicator';
import SwipePager, { PagerScreen } from './SwipePager';
import CommandPanel from './CommandPanel';
import TopBar from './TopBar';
import SquadPitch from '@/components/squad/SquadPitch';
import { FixturesBoard } from '@/components/intents/FixturesBoard';
import { migrateLegacyMainLeague, readMainLeagueFor, writeMainLeagueFor } from '@/lib/main-league';
import { useEoPoll } from '@/lib/use-eo-poll';
import { validateTeamId } from '@/lib/squad-context';
import type { EoPollResponse } from '@/lib/types';

// Pager screen order: 0 Calendario · 1 Squad · 2 Chat (home) · 3 Commands (labels: pager.* in the dictionary).
const CHAT_SCREEN = 2;

export default function ChatShell() {
  const { user } = useUser();
  const { locale } = useLocale();
  const t = useT();
  const pagerLabels = [t('pager.calendar'), t('pager.squad'), t('pager.chat'), t('pager.commands')];
  // The compare wizard composes a real command into the user's bubble: the one of the language showing.
  const compareCommand = translate(locale, 'slash.comparar.command');
  const clerkTier = (user?.publicMetadata?.tier as QuotaBucket | undefined) ?? 'free';
  // Dev-only impersonation, mirrors WcChatShell — read after mount to avoid a
  // hydration mismatch on the cookie. Always undefined in production.
  const [devTier, setDevTier] = useState<QuotaBucket | undefined>(undefined);
  useEffect(() => {
    setDevTier(readDevTier());
  }, []);
  const tier = devTier ?? clerkTier;
  // Premium web-search opt-in (sticky globe toggle). Mirrors WcChatShell: the
  // backend (WEB_SEARCH_TIERS) is still the source of truth for the gate —
  // this only governs the toggle's UI affordance.
  const webSearchAvailable = QUOTA_BUCKETS[tier]?.webSearch ?? false;
  const [webSearchOn, setWebSearchOn] = useState(false);
  const [messages, setMessages] = useState<Message[]>([]);
  const [loading, setLoading] = useState(false);
  const [sessionId, setSessionId] = useState<string | null>(null);
  // Message id whose "Seguir conversación" button was tapped — arms the
  // NEXT send to use the session path. Reset after every send.
  const [followUpArmedFor, setFollowUpArmedFor] = useState<string | null>(null);
  // Guided Comparison flow: armed when a compare `/comparar` clarification turn
  // arrives with backend suggestions. Tied to the LATEST assistant turn only.
  // A manual send while armed is composed into the wizard's answer (see
  // sendMessage) unless it's an explicit "/" or "@" escape hatch.
  const [compareWizard, setCompareWizard] = useState<CompareWizardState | null>(null);
  // Single-tap disambiguation wizard for an ambiguous single-player lookup
  // (e.g. "Joao Pedro" matching two players). Sibling to compareWizard, not
  // a variant of it — one tap fully resolves the turn, no A/B composition.
  const [playerPickWizard, setPlayerPickWizard] = useState<PlayerPickWizardState | null>(null);
  const [squadContext, setSquadContext] = useState<SquadContext | null>(null);
  // Incremented after each completed turn so QuotaIndicator re-fetches quota
  const [quotaRefreshTrigger, setQuotaRefreshTrigger] = useState(0);
  // U2 pager state — see PAGER_LABELS (Calendario · Squad · Chat · Commands)
  const [screen, setScreen] = useState(CHAT_SCREEN);
  const [insert, setInsert] = useState<InsertRequest | null>(null);
  const [teamId, setTeamId] = useState<number | null>(null);
  const [teamName, setTeamName] = useState<string | null>(null);
  // The user's main mini-league (EO of "my league"): a per-browser preference kept PER TEAM (lib/main-league.ts).
  // Held with the team it belongs to and only used while that team is the connected one, so a league is never
  // paired with another team's id, not even in the render between two updates. Disconnecting drops the
  // in-memory value only; the stored one comes back with its team.
  const [mainLeague, setMainLeague] = useState<{ teamId: number; leagueId: number } | null>(null);
  const mainLeagueId = mainLeague != null && mainLeague.teamId === teamId ? mainLeague.leagueId : null;
  const adoptTeamLeague = useCallback((team: number | null) => {
    const leagueId = readMainLeagueFor(team);
    setMainLeague(team != null && leagueId != null ? { teamId: team, leagueId } : null);
  }, []);
  useEffect(() => {
    migrateLegacyMainLeague();
    // The stored team id is usable at once: a question sent before the squad panel's reconnect finishes
    // must still carry team_id (the panel confirms or clears it through onTeamIdChange).
    try {
      const stored = validateTeamId(localStorage.getItem('fpl_team_id') ?? '');
      if (stored != null) {
        setTeamId((cur) => cur ?? stored);
        adoptTeamLeague(stored);
      }
    } catch { /* storage unavailable */ }
  }, [adoptTeamLeague]);
  const [gw, setGw] = useState<number | null>(null);

  // A "computing" EO answer is polled for on its own (no model): when the card is ready it replaces the
  // bubble's text and card in place. At most one poll per conversation (lib/use-eo-poll.ts).
  // The polled answer is a deterministic card, not the model's "not ready yet" turn it replaces: every field the
  // bubble reads is set here (outcome gates the card in selectIntentView; llm_used / synthesis_turn drive the
  // outline and the verdict band; supported / review_passed / degraded keep the response coherent).
  const messagesRef = useRef<Message[]>([]);
  messagesRef.current = messages;
  const handleEoReady = useCallback((messageId: string, reply: EoPollResponse) => {
    const isLatest = messagesRef.current[messagesRef.current.length - 1]?.id === messageId;
    setMessages((prev) =>
      prev.map((m) =>
        m.id === messageId && m.response != null
          ? {
              ...m,
              text: reply.text ?? m.text,
              outcome: 'ok',
              llmUsed: false,
              degraded: false,
              response: {
                ...m.response,
                final_text: reply.text ?? m.response.final_text,
                outcome: 'ok',
                supported: true,
                review_passed: true,
                llm_used: false,
                synthesis_turn: null,
                degraded: false,
                generic_card: reply.generic_card ?? m.response.generic_card,
                suggestions: reply.suggestions ?? null,
                pending: null,
              },
            }
          : m,
      ),
    );
    // Chips are armed like on a normal turn, but only under the latest bubble: a late poll must not take the
    // wizard from a newer turn.
    if (!isLatest) return;
    const leaguePicks = (reply.suggestions ?? []).filter(isLeaguePickSuggestion);
    const rewrites = (reply.suggestions ?? []).filter(isRewriteSuggestion);
    if (reply.status === 'needs_league' && leaguePicks.length > 0) {
      setPlayerPickWizard({ options: leaguePicks, sessionId });
    } else if (rewrites.length > 0) {
      setPlayerPickWizard({ options: rewrites, sessionId });
    }
  }, [sessionId]);
  // Start the EO jobs as soon as a team (and main league) is known, so the first EO question finds them done.
  // Debounced so the league restored from storage right after the team lands in ONE call; the backend memoises
  // per user and gameweek and rate-limits, and every failure is ignored.
  useEffect(() => {
    if (teamId == null) return;
    const timer = setTimeout(() => {
      try {
        void eoWarm({ team_id: teamId, league_id: mainLeagueId }).catch(() => {});
      } catch {
        /* a warm-up is never worth an error */
      }
    }, 1500);
    return () => clearTimeout(timer);
  }, [teamId, mainLeagueId]);

  const { state: eoPoll, start: startEoPoll, cancel: cancelEoPoll, retry: retryEoPoll } = useEoPoll({
    teamId,
    locale,
    onReady: handleEoReady,
  });

  // A REAL team change is A -> B or A -> none (not none -> A on mount/reconnect, not A -> A): what was built for
  // team A must not outlive it. The league picker would store A's league under B, an EO poll would go on with B's
  // team id and A's league id (an in-flight A reply is dropped with it), and A's plan_to_sign state would ride B's
  // next question.
  const teamIdRef = useRef<number | null>(null);
  teamIdRef.current = teamId;
  const handleTeamIdChange = useCallback((id: number | null, name: string | null) => {
    const previous = teamIdRef.current;
    teamIdRef.current = id;
    setTeamId(id);
    setTeamName(name);
    adoptTeamLeague(id); // that team's stored league, or none; a disconnect only empties the in-memory value
    if (previous != null && previous !== id) {
      cancelEoPoll();
      setPlayerPickWizard(null);
      setMessages((prev) =>
        prev.map((m) => (m.response?.plan_state != null ? { ...m, response: { ...m.response, plan_state: null } } : m)),
      );
    }
    if (id == null) {
      cancelEoPoll();
      setGw(null);
    }
  }, [cancelEoPoll, adoptTeamLeague]);

  // Drop text into the chat input and snap back to the chat screen.
  // `placeholder` (e.g. "p.ej. Haaland") hints the required argument when
  // inserting a bare slash command from the command panel.
  const handleInsert = useCallback((text: string, placeholder?: string) => {
    setInsert({ text, nonce: Date.now(), placeholder });
    setScreen(CHAT_SCREEN);
  }, []);

  // Deep-link seed: /chat?q=... (e.g. from the /fixtures page) prefills the
  // composer (no auto-send, matching command-panel/pitch inserts). Cleared from
  // the URL so a refresh doesn't re-seed.
  useEffect(() => {
    const seed = new URLSearchParams(window.location.search).get('q');
    if (seed) {
      handleInsert(seed);
      window.history.replaceState(null, '', window.location.pathname);
    }
  }, [handleInsert]);

  // Arm follow-up mode for the next message, anchored to this reply.
  const handleFollowUp = useCallback((messageId: string) => {
    setFollowUpArmedFor(messageId);
  }, []);

  const cancelFollowUp = useCallback(() => {
    setFollowUpArmedFor(null);
  }, []);

  // "Not this" was tapped: the next typed message says so, once.
  const notThisRef = useRef(false);

  const sendMessage = useCallback(async (
    rawInput: string,
    selectedPlayerId?: number,
    selectedPlayerSessionId?: string | null,
    // A league the user has just picked: it goes on THIS request, before the state update lands.
    leagueIdOverride?: number | null,
  ) => {
    const teamAtSend = teamIdRef.current; // the team this question is asked for
    const trimmed = rawInput.trim();
    if (!trimmed || loading) return;

    // If a compare wizard is armed, a plain typed reply (not another slash
    // command, not an @resource query) answers the wizard's outstanding
    // question rather than firing an unrelated query — composed into the
    // same canonical "/comparar A vs B" text a chip tap already sends
    // (handleSuggestionPick), so typed and tapped answers converge on the
    // identical ComparisonCard. An explicit "/..." or "@..." send is the
    // escape hatch out of the wizard into something else.
    const isEscapeHatch = /^[/@]/.test(trimmed);
    const input =
      selectedPlayerId == null && compareWizard != null && !isEscapeHatch
        ? compareWizard.playerA == null
          ? `${compareCommand} ${trimmed}`
          : `${compareCommand} ${compareWizard.playerA} vs ${trimmed}`
        : trimmed;

    // Recognized slash commands (/capitan, /comparar, /transferencia, ...) are
    // sent to the backend RAW, with the leading command intact and no
    // intent_hint. The backend's prompt-registry decision_router parses the
    // literal "/command args" text natively — including bare commands with no
    // argument (correctly triggering needs_clarification) — for every
    // registered prompt. Stripping the prefix and attaching the legacy
    // intent_hint bias here actively breaks routing for some intents (e.g.
    // captain_score, player_fixture_run): _try_route_with_hint's canonical
    // templates were designed for a bare argument, not the leading-slash form,
    // and for commands with no argument the previous `parsed.question || input`
    // fallback (question is "" and falsy) re-introduced the raw slash text
    // anyway while still attaching the hint, hitting the same bug from the
    // other direction. Only non-slash free text gets no hint at all (unchanged).
    const effectiveQuestion = input;
    const intentHint = null;

    const userMessage: Message = {
      id: generateId(),
      role: 'user',
      text: input,
    };

    // @resource queries (@puntos, @lesionados, ...) are stateless lookups
    // only supported on the /ask (ask_v2) path — /session/{id}/ask still
    // runs the legacy respond() pipeline, which doesn't recognize them.
    const isResourceQuery = effectiveQuestion.trim().startsWith('@');
    const isFollowUp =
      !isResourceQuery &&
      (followUpArmedFor != null || (selectedPlayerId != null && selectedPlayerSessionId != null));
    // Named for readability, not because the value would otherwise be lost:
    // followUpArmedFor is closure-captured at this point in the running
    // call, so setFollowUpArmedFor(null) below only affects future renders.
    const armedForId = followUpArmedFor;

    setMessages((prev) => [...prev, userMessage]);
    cancelEoPoll(); // a new question ends any EO poll still running
    setLoading(true);
    setFollowUpArmedFor(null);
    // Every send clears the (now-resolved-or-abandoned) wizard state; if the
    // response below carries fresh suggestions, it gets re-armed at line ~250.
    setCompareWizard(null);
    setPlayerPickWizard(null);

    try {
      let response: AskResponse;
      let responseSessionId: string | null = null;

      const planState = planStateForNextTurn(messages);
      // A typed message right after a query answer carries that answer's spec, as the card shows it now.
      const queryContext = queryContextForNextTurn(messages, notThisRef.current);
      notThisRef.current = false;
      const requestBody = {
        question: effectiveQuestion,
        // The language the user is looking at governs the whole answer; the question's language only affects routing.
        locale,
        ...(selectedPlayerId != null ? { selected_player_id: selectedPlayerId } : {}),
        intent_hint: intentHint,
        // squad_context is passed on every turn; null when no team connected
        squad_context: squadContext ?? null,
        // team_id enables get_my_squad server-side (i39); null when no team connected
        team_id: teamId ?? null,
        // main_league_id enables get_league_eo server-side; only meaningful with a team, so null without one
        main_league_id: teamId != null ? (leagueIdOverride ?? mainLeagueId ?? null) : null,
        // plan_to_sign follow-up: the previous answer's plan state, this turn only (lib/plan-state.ts).
        ...(planState ? { plan_state: planState } : {}),
        // Explicit opt-in only — never silent. Gated by tier eligibility so
        // an ineligible user can't spend a request on a feature the backend
        // would reject anyway (defense-in-depth; the UI already locks the
        // toggle).
        web_search_requested: webSearchOn && webSearchAvailable,
        ...(queryContext ? { query_context: queryContext } : {}),
      };

      if (isFollowUp) {
        let activeId = selectedPlayerSessionId ?? sessionId;
        if (activeId === null) {
          // Brand-new session — seed it from the prior turn's already-in-
          // memory response, so follow-up resolvers (comparison, transfer,
          // etc.) have context on the very first follow-up instead of
          // starting blank. Seeding only happens here, at creation time:
          // the existing non-follow-up branch below already clears
          // sessionId back to null on every ordinary send, so there is no
          // stale-session path where a later follow-up would reuse this
          // session without a chance to reseed.
          const priorMessage = armedForId
            ? messages.find((m) => m.id === armedForId)
            : undefined;
          const seed = buildSessionSeed(priorMessage?.response) ?? undefined;
          const created = await createSession(seed);
          activeId = created.session_id;
          setSessionId(activeId);
        }
        try {
          response = await sessionAsk(activeId, requestBody);
          responseSessionId = activeId;
        } catch (err) {
          if (err instanceof FplApiError && err.status === 404) {
            setSessionId(null);
          }
          throw err;
        }
      } else {
        // Not a follow-up: this is a brand-new conversation. Drop any
        // active session so prior context doesn't leak into resolution.
        if (sessionId) {
          clearSession(sessionId).catch(() => { /* ignore — may already be expired */ });
          setSessionId(null);
        }
        response = await ask(requestBody);
      }

      // The answer took seconds: if the team changed meanwhile, keep its text and card but not what belongs to the
      // old team (chips that arm a picker, an EO poll marker, the plan state for the next turn).
      if (teamIdRef.current !== teamAtSend) {
        response = { ...response, suggestions: null, pending: null, plan_state: null };
      }
      const assistantMessage: Message = {
        id: generateId(),
        role: 'assistant',
        text: response.final_text,
        outcome: response.outcome,
        llmUsed: response.llm_used,
        degraded: response.degraded,
        response,
      };
      setMessages((prev) => [...prev, assistantMessage]);
      if (response.pending != null) startEoPoll(assistantMessage.id, response.pending);
      // Three chip flows share the single `suggestions` field, so each arming
      // check must be exclusive of the other two or a turn would arm the wrong
      // wizard. The discriminators, in the order tested below:
      //   1. rewrite kinds ('prompt_rewrite', 'historical_player_rewrite')
      //      → pick-one, re-sends a whole command/question verbatim.
      //      Tested FIRST and intent-agnostic: these arrive on a compare turn
      //      (among others), so the compare-wizard check below would otherwise
      //      claim them and feed a full command into an A/B name slot.
      //   2. intent 'compare_players'   → two-step A/B name composition.
      //   3. intent in WIZARD_ARMING_INTENTS (player_snapshot, player_form)
      //      → pick-one, re-sends a stable id. Mirror of the backend's
      //      WIZARD_ARMING_TOOLS (lib/wizard-arming.ts).
      //
      // Compare seeding: if the user already typed a single name
      // ("/comparar Gabriel"), needs_clarification only fires because the
      // SECOND name is missing (two valid names would have resolved to
      // outcome=ok) — so any leftover text after the command prefix is safe to
      // seed as playerA and jump straight to step 2. Skip seeding when a
      // two-name connector is present (e.g. "Gabriel vs Bogus"): a comparison
      // was attempted and failed for another reason, and seeding the whole
      // phrase as one name would be nonsensical.
      const promptRewriteOptions = (response.suggestions ?? []).filter(isRewriteSuggestion);
      const hasPromptRewrite = promptRewriteOptions.length > 0;
      // 0. "Which league?" chips (get_league_eo): pick-one, the tap stores the league and re-asks.
      const leaguePickOptions = (response.suggestions ?? []).filter(isLeaguePickSuggestion);
      if (!hasPromptRewrite && leaguePickOptions.length > 0) {
        setPlayerPickWizard({ options: leaguePickOptions, sessionId: responseSessionId });
      }
      if (hasPromptRewrite) {
        setPlayerPickWizard({ options: promptRewriteOptions, sessionId: responseSessionId });
      }
      if (
        !hasPromptRewrite &&
        response.intent === 'compare_players' &&
        response.suggestions != null &&
        response.suggestions.length > 0
      ) {
        const afterCommand = input.replace(/^\/(comparar|compare)\s*/i, '').trim();
        const hasConnector = /\b(por|for|vs|y|and)\b|,/i.test(afterCommand);
        const seededA = afterCommand.length > 0 && !hasConnector ? afterCommand : null;
        setCompareWizard({ playerA: seededA, options: response.suggestions });
      }
      if (
        !hasPromptRewrite &&
        WIZARD_ARMING_INTENTS.has(response.intent ?? '') &&
        response.suggestions != null &&
        response.suggestions.length > 0
      ) {
        const stableIdOptions = response.suggestions.filter(isStableIdSuggestion);
        if (stableIdOptions.length === response.suggestions.length) {
          setPlayerPickWizard({ options: stableIdOptions, sessionId: responseSessionId });
        }
      }
      // Refresh quota indicator after every completed turn
      setQuotaRefreshTrigger((n) => n + 1);
    } catch (err) {
      const errorText =
        err instanceof FplApiError
          ? apiErrorText(err, locale)
          : t('chat.unexpectedError');

      const errorMessage: Message = {
        id: generateId(),
        role: 'assistant',
        text: errorText,
        isError: true,
      };
      setMessages((prev) => [...prev, errorMessage]);
    } finally {
      setLoading(false);
    }
  }, [loading, followUpArmedFor, sessionId, squadContext, webSearchOn, webSearchAvailable, messages, compareWizard, locale, teamId, mainLeagueId, compareCommand, t, cancelEoPoll, startEoPoll]);

  // Guided Comparison: a chip tap. First tap stores player A client-side (no
  // round trip) and swaps the question to step 2. Second tap sends the canonical
  // `comparar {A} vs {B}` question through the normal send path — sendMessage
  // clears the wizard — so the wizard and free-text "A vs B" converge on the
  // identical ComparisonCard by construction.
  const handleSuggestionPick = useCallback((sendText: string) => {
    if (!compareWizard) return;
    if (compareWizard.playerA == null) {
      // First pick: store player A, swap to step 2 (no round trip).
      setCompareWizard({ playerA: sendText, options: compareWizard.options });
    } else {
      // Second pick: send canonical compare text; sendMessage clears the wizard.
      sendMessage(`${compareCommand} ${compareWizard.playerA} vs ${sendText}`);
    }
  }, [compareWizard, sendMessage, compareCommand]);

  // Single-tap player disambiguation. Two chip shapes land here:
  //
  // - rewrite kinds (prompt_rewrite, historical_player_rewrite): send_text is
  //   a complete command/question ("/comparar Cole Palmer vs Saka", "puntos de
  //   Mohamed Salah (LIV) en la temporada 2025-2026"). Sent verbatim as plain
  //   text with NO selected_player_id — attaching the id would hand off to a
  //   single-player lookup and drop the rest on the floor; for the historical
  //   chip there is no id at all, its ids belong to another season's store.
  // - stable id: show the friendly label in the user bubble, but submit the
  //   FPL element id as authoritative data. If the ambiguity came from a
  //   session turn, keep the selection in that session.
  const handlePlayerPick = useCallback((suggestion: Suggestion) => {
    if (isLeaguePickSuggestion(suggestion)) {
      // "Make this my league": remember it (per browser, next to the team id) and answer for it now.
      if (teamId != null) {
        writeMainLeagueFor(teamId, suggestion.league_id);
        setMainLeague({ teamId, leagueId: suggestion.league_id });
      }
      sendMessage(suggestion.send_text, undefined, null, suggestion.league_id);
      return;
    }
    if (isRewriteSuggestion(suggestion)) {
      sendMessage(suggestion.send_text);
      return;
    }
    if (suggestion.player_id == null) return;
    sendMessage(suggestion.label, suggestion.player_id, playerPickWizard?.sessionId ?? null);
  }, [playerPickWizard, sendMessage, teamId]);

  // Quick commands ("Vistas rápidas") are complete queries — send immediately
  // and jump to the chat screen, skipping the edit step.
  const handleSend = useCallback((text: string) => {
    setScreen(CHAT_SCREEN);
    sendMessage(text);
  }, [sendMessage]);

  // Cards inside a message (the player card's signal pills) send their
  // question through the normal path, like a typed one.
  const askFromCard = useCallback((question: string) => {
    sendMessage(question);
  }, [sendMessage]);

  // Door v2 keeps what is on screen in the message itself, so the follow-up and the shared picture read it there.
  // `context_ignored` is the one array every copy of an answer shares: it names the answer across edits.
  const changeAnswerV2 = useCallback((answer: QueryBlockV2, change: (query: QueryBlockV2) => QueryBlockV2) => {
    setMessages((prev) =>
      prev.map((m) => {
        const query = m.response?.query;
        return m.response != null && isQueryV2(query) && query.context_ignored === answer.context_ignored
          ? { ...m, cardEdits: (m.cardEdits ?? 0) + 1, response: { ...m.response, query: change(query) as unknown as QueryBlock } }
          : m;
      }),
    );
  }, []);

  // Query cards: a tap replaces that message's card and text where they are (POST /card: no bubble, no model);
  // "Not this" hands over the composer.
  const queryActions = useMemo(() => ({
    updatePart: (answer: QueryBlockV2, index: number, card: ComposedCardData) =>
      changeAnswerV2(answer, (query) => ({
        ...query,
        parts: query.parts.map((part, i) => (i === index ? { ...part, card } : part)),
      })),
    showPart: (answer: QueryBlockV2, index: number) =>
      changeAnswerV2(answer, (query) => ({ ...query, visible_part: index })),
    edit: async (card: QueryBlock, change: QueryCardChange) => {
      const body = await fetchQueryCard(change, card.lang);
      const fields = {
        final_text: body.final_text,
        outcome: body.outcome,
        supported: body.supported,
        review_passed: body.review_passed,
      };
      setMessages((prev) =>
        prev.map((m) =>
          m.response != null && m.response.query === card
            ? {
                ...m,
                text: body.final_text,
                outcome: body.outcome,
                cardEdits: (m.cardEdits ?? 0) + 1,
                response: { ...m.response, ...fields, query: body.card },
              }
            : m,
        ),
      );
    },
    correct: () => {
      notThisRef.current = true;
      handleInsert('');
    },
  }), [handleInsert, changeAnswerV2]);

  // The club chip under a player answer: appends that club's card with no user bubble (POST /card, no model).
  // A second tap while it is still the latest only scrolls to it. A failure is thrown to the chip.
  const openTeamCard = useCallback(async (chip: TeamChipMeta) => {
    const scrollIfLatest = () => {
      if (!isLatestTeamCard(messagesRef.current[messagesRef.current.length - 1], chip.team_id)) return false;
      const cards = visibleTeamCards(document);
      cards[cards.length - 1]?.scrollIntoView({ block: 'nearest' });
      return true;
    };
    if (scrollIfLatest()) return;
    const response = teamCardResponse(await fetchTeamCard(chip.team_id, locale));
    if (scrollIfLatest()) return;
    setMessages((prev) => [
      ...prev,
      { id: generateId(), role: 'assistant', text: response.final_text, outcome: 'ok', llmUsed: false, response },
    ]);
  }, [locale]);

  const isEmpty = messages.length === 0;

  return (
    <div className="flex flex-col h-screen">
      <TopBar teamName={teamName} gw={gw} />

      <SwipePager workspace screen={screen} onScreenChange={setScreen} labels={pagerLabels}>
        {/* SCREEN 0 — Calendario (fixture ticker, deep-links into chat) */}
        <PagerScreen maxWidth={1280}>
          <div className="h-full overflow-y-auto rounded-card border border-white/10 bg-bf-surface p-3">
            <FixturesBoard onAsk={handleSend} />
          </div>
        </PagerScreen>

        {/* SCREEN 1 — Squad pitch */}
        <PagerScreen maxWidth={1120}>
          <SquadPitch teamId={teamId} onAskPlayer={handleSend} onGw={setGw} />
        </PagerScreen>

        {/* SCREEN 2 — Chat (home) */}
        <PagerScreen maxWidth={672}>
          <div className="h-full flex flex-col rounded-card border border-white/10 bg-bf-surface overflow-hidden">
            <header className="px-4 py-3 border-b border-white/10 flex-shrink-0 space-y-2 bg-black/25">
              <div className="flex items-center gap-2">
                <h1 className="text-[10px] font-bold uppercase tracking-widest text-bf-text/50 leading-none">{t('chat.heading')}</h1>
                <span className="w-1.5 h-1.5 rounded-full bg-bf-turquoise" />
              </div>

              {/* Squad context row */}
              <SquadContextPanel onContextChange={setSquadContext} onTeamIdChange={handleTeamIdChange} />
            </header>

            <div className="flex-1 overflow-hidden flex flex-col min-h-0">
              {isEmpty ? (
                <div className="flex-1 flex flex-col items-center justify-center gap-6 px-4">
                  <p className="text-bf-gray text-sm">
                    {t('chat.empty')}
                  </p>
                  <StarterPrompts onSelect={sendMessage} />
                </div>
              ) : (
                <ChatAskProvider ask={askFromCard}>
                <QueryActionsProvider value={queryActions}>
                  <MessageList
                    messages={messages}
                    loading={loading}
                    onFollowUp={handleFollowUp}
                    followUpArmedFor={followUpArmedFor}
                    compareWizard={compareWizard}
                    onSuggestionPick={handleSuggestionPick}
                    playerPickWizard={playerPickWizard}
                    onPlayerPick={handlePlayerPick}
                    onOpenTeam={openTeamCard}
                    pendingEo={
                      eoPoll != null
                        ? { messageId: eoPoll.messageId, tool: eoPoll.marker.tool, etaS: eoPoll.marker.eta_s, timedOut: eoPoll.timedOut }
                        : null
                    }
                    onRetryEo={retryEoPoll}
                  />
                </QueryActionsProvider>
                </ChatAskProvider>
              )}
            </div>

            <div className="chat-composer flex-shrink-0 px-3 pb-3 pt-2 space-y-2 border-t border-white/5">
              {followUpArmedFor && (
                <button
                  onClick={cancelFollowUp}
                  className="flex items-center gap-1.5 text-[11px] font-medium text-bf-turquoise bg-bf-turquoise/10 border border-bf-turquoise/40 rounded-full px-2.5 py-1"
                >
                  <span className="w-1.5 h-1.5 rounded-full bg-bf-turquoise" />
                  {t('chat.followUpArmed')}
                </button>
              )}
              <InputBar
                onSubmit={sendMessage}
                disabled={loading}
                insert={insert}
                webSearch={{
                  enabled: webSearchOn,
                  onToggle: () => setWebSearchOn((v) => !v),
                  available: webSearchAvailable,
                  upgradeUrl: '/subscribe',
                }}
              />
              <div className="flex justify-end">
                <QuotaIndicator userId={user?.id} tier={tier} refreshTrigger={quotaRefreshTrigger} />
              </div>
            </div>
          </div>
        </PagerScreen>

        {/* SCREEN 3 — Quick commands */}
        <PagerScreen maxWidth={520}>
          <div className="h-full rounded-card border border-white/10 bg-bf-surface overflow-hidden">
            <CommandPanel onInsert={handleInsert} onSend={handleSend} />
          </div>
        </PagerScreen>
      </SwipePager>
    </div>
  );
}
