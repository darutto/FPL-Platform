"""
fpl_grounded_assistant.orch_config
====================================
Phase Orch-4a: Orchestration feature-flag configuration.

Reads environment variables to determine whether the LLM-orchestration path
is enabled and which provider to use.  The flag is **OFF by default**.

When OFF: ``respond()`` behaves identically to the pre-Orch-4a baseline.
When ON:  ``respond()`` delegates to ``ask_orchestrated()`` at the shared
          backend point; successful results are mapped to ``FinalResponse``.
          Any orchestration failure silently falls back to the deterministic
          path, preserving safe grounded behavior.

Environment variables
---------------------
FPL_ORCH_ENABLED
    Set to ``"1"``, ``"true"``, ``"yes"``, or ``"on"`` (case-insensitive) to
    enable orchestration.  Any other value (or absent) means OFF.
    Default: OFF.

FPL_ORCH_PROVIDER
    Optional provider string passed to ``ask_orchestrated(provider=...)``.
    Valid values: ``"anthropic"``, ``"openai"``, ``"gemini"``.
    When absent or empty, defaults to ``None`` (Anthropic-first auto-detect).
    Default: None (auto-detect).

FOOTBALL_INTELLIGENCE_ENABLED
    Uses the same truthy values as ``FPL_ORCH_ENABLED`` to offer the FI-7b
    tool shells to the LLM.  Any other value (or absent) means OFF.
    Default: OFF.

Design notes
------------
* ``is_orch_enabled()`` is called once per ``respond()`` invocation; it reads
  the env var fresh each call so tests can toggle the flag without restarting.
* No global mutable state; side-effect free on import.
* The two public functions are the only coupling point — nothing else in the
  package reads these env vars directly.
"""
from __future__ import annotations

import os


# ---------------------------------------------------------------------------
# Public env-var name constants
# ---------------------------------------------------------------------------

#: Environment variable that enables orchestration when set to a truthy value.
ORCH_ENABLED_ENV: str = "FPL_ORCH_ENABLED"

#: Environment variable that selects the LLM provider for orchestration.
ORCH_PROVIDER_ENV: str = "FPL_ORCH_PROVIDER"

#: Environment variable for the per-call LLM timeout in seconds (float).
ORCH_TIMEOUT_ENV: str = "FPL_ORCH_TIMEOUT_S"

#: Environment variable for the maximum number of retry attempts (int, 0–3).
ORCH_MAX_RETRIES_ENV: str = "FPL_ORCH_MAX_RETRIES"

#: Environment variable for explicit model override (any provider).
ORCH_MODEL_ENV: str = "FPL_ORCH_MODEL"

#: Environment variable that offers FI-7b tools when set to a truthy value.
FOOTBALL_INTELLIGENCE_ENABLED_ENV: str = "FOOTBALL_INTELLIGENCE_ENABLED"
QUERY_LAYER_ENV: str = "FPL_QUERY_LAYER"
#: Query door v2 (composable answers, PR 6). Needs ``FPL_COMPOSER`` too: its chips and pills run through it.
QUERY_DOOR_V2_ENV: str = "FPL_QUERY_DOOR_V2"

#: Offers the get_near_rank_eo tool (EO around the user's rank) when truthy. Default OFF.
NEAR_RANK_EO_ENABLED_ENV: str = "FPL_NEAR_RANK_EO_ENABLED"

#: Offers the get_league_eo tool (EO of the user's mini-league) when truthy. Default OFF.
LEAGUE_EO_ENABLED_ENV: str = "FPL_LEAGUE_EO_ENABLED"

#: Offers the get_tier_eo tool (EO of the top 10K, read from the published file) when truthy. Default OFF.
TIER_EO_ENABLED_ENV: str = "FPL_TIER_EO_ENABLED"

#: Experiment-only: retain evaluator verdicts but skip the context-losing retry.
ORCH_EVAL_VERDICT_ONLY_ENV: str = "FPL_ORCH_EVAL_VERDICT_ONLY"

#: Experiment-only: request a machine-readable evaluation block in final prose.
ORCH_EXPERIMENT_OUTPUT_ENV: str = "FPL_ORCH_EXPERIMENT_OUTPUT"

#: Experiment treatment: enable cumulative bounded tool execution rounds.
ORCH_LOOP_ENABLED_ENV: str = "FPL_ORCH_LOOP_ENABLED"

#: Maximum tool-execution rounds for the cumulative loop.
ORCH_MAX_ROUNDS_ENV: str = "FPL_ORCH_MAX_ROUNDS"

#: Experiment treatment: select the loop-aware system prompt variant.
ORCH_LOOP_PROMPT_ENV: str = "FPL_ORCH_LOOP_PROMPT"


# ---------------------------------------------------------------------------
# Internal defaults
# ---------------------------------------------------------------------------

#: Default call timeout used when ``FPL_ORCH_TIMEOUT_S`` is absent or invalid.
DEFAULT_TIMEOUT_S: float = 20.0

#: Default model identifiers per provider (used by get_orch_model).
_PROVIDER_DEFAULT_MODELS: dict[str, str] = {
    "gemini":    "gemini-3.5-flash",
    "openai":    "gpt-5.6-luna",
    "anthropic": "claude-haiku-4-5-20251001",
}

#: Default max retries used when ``FPL_ORCH_MAX_RETRIES`` is absent or invalid.
DEFAULT_MAX_RETRIES: int = 1

#: Default tool-execution rounds for the experiment loop.
DEFAULT_MAX_ROUNDS: int = 3


# ---------------------------------------------------------------------------
# Internal
# ---------------------------------------------------------------------------

_TRUTHY: frozenset[str] = frozenset({"1", "true", "yes", "on"})


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def is_orch_enabled() -> bool:
    """Return ``True`` when ``FPL_ORCH_ENABLED`` is set to a truthy value.

    Reads the environment variable fresh on each call — tests can toggle the
    flag between calls without restarting the process.

    Returns
    -------
    bool
        ``True`` when orchestration is enabled; ``False`` (default) otherwise.

    Examples
    --------
    >>> import os
    >>> os.environ.pop("FPL_ORCH_ENABLED", None)
    >>> is_orch_enabled()
    False
    >>> os.environ["FPL_ORCH_ENABLED"] = "1"
    >>> is_orch_enabled()
    True
    """
    return os.environ.get(ORCH_ENABLED_ENV, "").strip().lower() in _TRUTHY


def is_football_intelligence_enabled() -> bool:
    """Return whether the FI-7b tool surface is enabled for this request."""
    return (
        os.environ.get(FOOTBALL_INTELLIGENCE_ENABLED_ENV, "")
        .strip()
        .lower()
        in _TRUTHY
    )


def is_query_layer_enabled() -> bool:
    """Whether the ``query`` door is offered (env FPL_QUERY_LAYER, default OFF). On, it replaces
    ``rank_players_by_metric`` in the model's tool list; off, nothing of the query layer is reachable."""
    return os.environ.get(QUERY_LAYER_ENV, "").strip().lower() in _TRUTHY


def is_query_door_v2_enabled() -> bool:
    """Whether the ``query`` door is offered with the v2 schema: ``FPL_QUERY_DOOR_V2`` and ``FPL_COMPOSER`` both on
    (default OFF). On, it wins over ``FPL_QUERY_LAYER``; off, door v1 behaves exactly as before."""
    from .query_spec_v2 import composer_enabled  # noqa: PLC0415

    return os.environ.get(QUERY_DOOR_V2_ENV, "").strip().lower() in _TRUTHY and composer_enabled()


def is_near_rank_eo_enabled() -> bool:
    """Whether the get_near_rank_eo tool is offered (env FPL_NEAR_RANK_EO_ENABLED, default OFF)."""
    return os.environ.get(NEAR_RANK_EO_ENABLED_ENV, "").strip().lower() in _TRUTHY


def is_league_eo_enabled() -> bool:
    """Whether the get_league_eo tool is offered (env FPL_LEAGUE_EO_ENABLED, default OFF)."""
    return os.environ.get(LEAGUE_EO_ENABLED_ENV, "").strip().lower() in _TRUTHY


def is_tier_eo_enabled() -> bool:
    """Whether the get_tier_eo tool is offered (env FPL_TIER_EO_ENABLED, default OFF)."""
    return os.environ.get(TIER_EO_ENABLED_ENV, "").strip().lower() in _TRUTHY


def is_orch_eval_verdict_only() -> bool:
    """Return whether evaluator rejection should be recorded without retrying."""
    return os.environ.get(ORCH_EVAL_VERDICT_ONLY_ENV, "").strip().lower() in _TRUTHY


def is_orch_experiment_output_enabled() -> bool:
    """Return whether the experiment-only structured-output suffix is enabled."""
    return os.environ.get(ORCH_EXPERIMENT_OUTPUT_ENV, "").strip().lower() in _TRUTHY


def is_orch_loop_enabled() -> bool:
    """Return whether the cumulative bounded orchestration loop is enabled."""
    return os.environ.get(ORCH_LOOP_ENABLED_ENV, "").strip().lower() in _TRUTHY


def is_orch_loop_prompt_enabled() -> bool:
    """Return whether the independent loop-aware prompt treatment is enabled."""
    return os.environ.get(ORCH_LOOP_PROMPT_ENV, "").strip().lower() in _TRUTHY


def get_orch_max_rounds() -> int:
    """Return tool-execution round cap, defaulting to 3 and clamped to [1, 5]."""
    raw = os.environ.get(ORCH_MAX_ROUNDS_ENV, "").strip()
    try:
        return max(1, min(int(raw), 5))
    except (TypeError, ValueError):
        return DEFAULT_MAX_ROUNDS


def get_orch_provider() -> str | None:
    """Return the value of ``FPL_ORCH_PROVIDER``, or ``None`` when absent/empty.

    The returned string is passed directly to ``ask_orchestrated(provider=...)``.
    ``None`` means Anthropic-first auto-detect (Orch-3b default).

    Returns
    -------
    str | None
        Provider string or ``None``.

    Examples
    --------
    >>> import os
    >>> os.environ.pop("FPL_ORCH_PROVIDER", None)
    >>> get_orch_provider() is None
    True
    >>> os.environ["FPL_ORCH_PROVIDER"] = "openai"
    >>> get_orch_provider()
    'openai'
    """
    val = os.environ.get(ORCH_PROVIDER_ENV, "").strip()
    return val if val else None


def get_orch_timeout() -> float:
    """Return the configured LLM call timeout in seconds.

    Reads ``FPL_ORCH_TIMEOUT_S``.  Falls back to :data:`DEFAULT_TIMEOUT_S`
    when the variable is absent, empty, or not a positive number.

    Returns
    -------
    float
        Timeout in seconds (always > 0).

    Examples
    --------
    >>> import os
    >>> os.environ.pop("FPL_ORCH_TIMEOUT_S", None)
    >>> get_orch_timeout() == DEFAULT_TIMEOUT_S
    True
    >>> os.environ["FPL_ORCH_TIMEOUT_S"] = "30"
    >>> get_orch_timeout()
    30.0
    """
    raw = os.environ.get(ORCH_TIMEOUT_ENV, "").strip()
    try:
        val = float(raw)
        return val if val > 0 else DEFAULT_TIMEOUT_S
    except (ValueError, TypeError):
        return DEFAULT_TIMEOUT_S


def get_orch_max_retries() -> int:
    """Return the configured maximum number of LLM retry attempts.

    Reads ``FPL_ORCH_MAX_RETRIES``.  Falls back to :data:`DEFAULT_MAX_RETRIES`
    when the variable is absent, empty, or not a non-negative integer.
    The value is capped at 3 regardless of what is configured.

    Returns
    -------
    int
        Max retries in range [0, 3].

    Examples
    --------
    >>> import os
    >>> os.environ.pop("FPL_ORCH_MAX_RETRIES", None)
    >>> get_orch_max_retries() == DEFAULT_MAX_RETRIES
    True
    >>> os.environ["FPL_ORCH_MAX_RETRIES"] = "0"
    >>> get_orch_max_retries()
    0
    """
    raw = os.environ.get(ORCH_MAX_RETRIES_ENV, "").strip()
    try:
        val = int(raw)
        return max(0, min(val, 3))
    except (ValueError, TypeError):
        return DEFAULT_MAX_RETRIES


def get_orch_model(provider: str | None = None) -> str:
    """Return the model identifier to use for orchestration.

    Reads ``FPL_ORCH_MODEL`` first (explicit override for any provider).
    Falls back to per-provider defaults in ``_PROVIDER_DEFAULT_MODELS``.

    Parameters
    ----------
    provider:
        Provider string (``"gemini"``, ``"openai"``, ``"anthropic"``, or
        ``None``).  ``None`` resolves to the Anthropic default.

    Returns
    -------
    str
        Model identifier ready to pass to ``ask_orchestrated(model=...)``.
    """
    explicit = os.environ.get(ORCH_MODEL_ENV, "").strip()
    if explicit:
        return explicit
    p = (provider or "anthropic").lower()
    return _PROVIDER_DEFAULT_MODELS.get(p, _PROVIDER_DEFAULT_MODELS["anthropic"])
