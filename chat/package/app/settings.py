import os

def env_bool(name: str, default: bool = False) -> bool:
    return str(os.getenv(name, str(default))).lower() == "true"


def env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except Exception:
        return default


def env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


class settings:
    APP_VERSION = os.getenv("APP_VERSION", "0.0.0")
    DEVELOP = os.getenv("DEVELOP", "false").lower() == "true"
    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
    JSON_FORMAT = os.getenv("JSON_FORMAT", "false").lower() == "true"

    POSTGRES_USER = os.getenv("POSTGRES_USER", "postgres")
    POSTGRES_PASSWORD = os.getenv("POSTGRES_PASSWORD", "postgres")
    POSTGRES_HOST = os.getenv("POSTGRES_HOST", "postgres")
    POSTGRES_PORT = os.getenv("POSTGRES_PORT", "5432")
    POSTGRES_DB = os.getenv("POSTGRES_DB", "whitelotus")

    # D5 FIX: Ollama local inference base URL
    OLLAMA_BASE_URL        = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")

    # Documentation site base URL — injected into product-help prompts so the
    # LLM always uses the real URL, never an invented one.
    # Dev default: http://localhost:3001  (docs container)
    # Prod: set DOCS_BASE_URL=https://54.81.1.130.nip.io/docs in .env.prod
    DOCS_BASE_URL          = os.getenv("DOCS_BASE_URL", "http://localhost:3001").rstrip("/")

    # Remote LLM only. Keep the service CPU/RAM-light for t2.small.
    LLM_PROVIDER          = os.getenv("LLM_PROVIDER", "openrouter")
    LLM_API_KEY           = os.getenv("LLM_API_KEY", "")
    # MODEL_NAME and every MODEL_NAME_* serve the respond step only; planning uses PLANNER_MODEL.
    MODEL_NAME            = os.getenv("MODEL_NAME", "qwen/qwen3.5-9b")
    # LiteLLM Auto Router is opt-in. When a tier model is omitted, it falls back
    # to MODEL_NAME so existing deployments keep working without new env vars.
    AUTO_ROUTER_ENABLED   = env_bool("AUTO_ROUTER_ENABLED", False)
    MODEL_NAME_SIMPLE     = os.getenv("MODEL_NAME_SIMPLE", MODEL_NAME).strip() or MODEL_NAME
    MODEL_NAME_MEDIUM     = os.getenv("MODEL_NAME_MEDIUM", MODEL_NAME).strip() or MODEL_NAME
    MODEL_NAME_COMPLEX    = os.getenv("MODEL_NAME_COMPLEX", MODEL_NAME).strip() or MODEL_NAME
    AUTO_ROUTER_MODEL_ALIAS = os.getenv("AUTO_ROUTER_MODEL_ALIAS", "whitelotus-auto").strip() or "whitelotus-auto"
    # The agent (planner) model decides one step at a time through native tool calling.
    # It is called directly through LiteLLM and never goes through the answer Auto Router.
    PLANNER_MODEL = os.getenv("PLANNER_MODEL", "openai/gpt-oss-120b").strip() or "openai/gpt-oss-120b"
    # Tried exactly once when the primary agent model fails. Empty disables the fallback.
    PLANNER_FALLBACK_MODEL = os.getenv("PLANNER_FALLBACK_MODEL", "").strip()
    OPENROUTER_BASE_URL   = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
    MAX_TOKENS             = int(os.getenv("MAX_TOKENS", "2048"))
    # Grounded answers over tool/document evidence should be low-variance.
    LLM_TEMPERATURE        = float(os.getenv("LLM_TEMPERATURE", "0.2"))
    # The respond step writes only from evidence, so its temperature is capped.
    RESPOND_TEMPERATURE    = min(0.2, max(0.0, env_float("RESPOND_TEMPERATURE", 0.2)))
    # Answer-generation reasoning control (OpenRouter only): low | medium | high.
    OPENROUTER_REASONING_EFFORT = os.getenv("OPENROUTER_REASONING_EFFORT", "").strip().lower()
    # Reasoning effort for the agent model. gpt-oss rejects "none", so none/minimal map to low.
    PLANNER_REASONING_EFFORT = os.getenv("PLANNER_REASONING_EFFORT", "low").strip().lower()
    if PLANNER_REASONING_EFFORT in {"none", "minimal", "off", ""}:
        PLANNER_REASONING_EFFORT = "low"
    if PLANNER_REASONING_EFFORT not in {"low", "medium", "high"}:
        PLANNER_REASONING_EFFORT = "low"
    # Completion budget for reasoning plus one tool call; finish_reason=length is retried
    # once with +50% before the turn fails explicitly.
    PLANNER_MAX_TOKENS = max(512, env_int("PLANNER_MAX_TOKENS", 3000))
    VERIFIER_MAX_TOKENS    = int(os.getenv("VERIFIER_MAX_TOKENS", "260"))
    LLM_TIMEOUT            = float(os.getenv("LLM_TIMEOUT", "45.0"))
    VERIFIER_TIMEOUT       = float(os.getenv("VERIFIER_TIMEOUT", "20.0"))
    ANSWER_VERIFICATION_ENABLED = env_bool("ANSWER_VERIFICATION_ENABLED", True)
    MAX_HISTORY_MESSAGES = int(os.getenv("MAX_HISTORY_MESSAGES", "20"))
    # Extra, older messages loaded only to build a short extractive digest of
    # earlier topics (see agent/history_context.py). 0 disables the digest.
    HISTORY_DIGEST_EXTRA_MESSAGES = max(0, int(os.getenv("HISTORY_DIGEST_EXTRA_MESSAGES", "40")))
    # Character budget for the saved-result view shown to the answering model.
    SAVED_RESULTS_CHARS = max(1000, int(os.getenv("SAVED_RESULTS_CHARS", "9000")))
    LEDGER_MAX_ENTRIES = max(5, env_int("LEDGER_MAX_ENTRIES", 30))
    LEDGER_MAX_PAGE_ITEMS = max(5, env_int("LEDGER_MAX_PAGE_ITEMS", 60))
    LEDGER_MAX_SHOWN_IDS = max(50, env_int("LEDGER_MAX_SHOWN_IDS", 500))
    AGENT_CONTEXT_CHARS = max(1000, int(os.getenv("AGENT_CONTEXT_CHARS", "9000")))
    # Retained for operator reference; no longer used as a per-message cap.
    # The general_qa path now enforces an aggregate history budget derived from
    # CONTEXT_WINDOW - MAX_TOKENS - SYSTEM_PROMPT_TOKENS - 20 (margin).
    MAX_HISTORY_MSG_CHARS = env_int("MAX_HISTORY_MSG_CHARS", 0)  # unused; kept for env compat
    # Model context window in tokens. Used to derive MAX_CONTEXT_BUDGET.
    # Default 4096 supports the tool/general_qa paths with MT=1200 and the
    # fixed SYSTEM_PROMPT + P0/P1 overhead reserve (startup minimum 3301).
    # Source modules are dynamic and are checked at invocation by _fit_to_budget.
    # Set to the actual model context window for large-context providers,
    # e.g. CONTEXT_WINDOW=131072 for Nemotron 550B on OpenRouter.
    CONTEXT_WINDOW = int(os.getenv("CONTEXT_WINDOW", "131072"))
    MEMORY_TTL = max(3600, env_int("MEMORY_TTL", 604800))
    CONVERSATION_SUMMARY_ENABLED = env_bool("CONVERSATION_SUMMARY_ENABLED", True)
    CONVERSATION_SUMMARY_MIN_TURNS = max(1, env_int("CONVERSATION_SUMMARY_MIN_TURNS", 1))
    CONVERSATION_SUMMARY_TIMEOUT_SECONDS = max(2.0, env_float("CONVERSATION_SUMMARY_TIMEOUT_SECONDS", 15.0))
    CONVERSATION_SUMMARY_FAILURE_COOLDOWN_SECONDS = max(30.0, env_float("CONVERSATION_SUMMARY_FAILURE_COOLDOWN_SECONDS", 300.0))
    CONVERSATION_SUMMARY_MAX_CHARS = max(800, env_int("CONVERSATION_SUMMARY_MAX_CHARS", 2200))
    CONVERSATION_SUMMARY_MAX_MESSAGES = max(6, env_int("CONVERSATION_SUMMARY_MAX_MESSAGES", 32))
    USER_MEMORY_ENABLED_DEFAULT = env_bool("USER_MEMORY_ENABLED_DEFAULT", True)
    USER_MEMORY_MAX_ACTIVE = max(1, env_int("USER_MEMORY_MAX_ACTIVE", 50))
    USER_MEMORY_CONTEXT_MAX_ITEMS = max(1, min(20, env_int("USER_MEMORY_CONTEXT_MAX_ITEMS", 20)))
    USER_MEMORY_CONTEXT_MAX_CHARS = max(400, env_int("USER_MEMORY_CONTEXT_MAX_CHARS", 1800))
    MAX_SUBQUERIES = env_int("MAX_SUBQUERIES", 3)
    MAX_EVIDENCE_CHUNKS = env_int("MAX_EVIDENCE_CHUNKS", 8)
    MAX_EVIDENCE_CHARS = env_int("MAX_EVIDENCE_CHARS", 24000)
    DOCUMENT_CONTEXT_MAX_CHARS = env_int("DOCUMENT_CONTEXT_MAX_CHARS", 36000)
    # Larger default batches = fewer map calls (faster, fewer rate-limit hits, better
    # cross-section coherence). document_ops still clamps this to the real window.
    MAX_DOCUMENT_OPERATION_BATCH_CHARS = env_int("MAX_DOCUMENT_OPERATION_BATCH_CHARS", 24000)
    # Output budget for each document map/reduce call. Reasoning models spend part of
    # this on hidden chain-of-thought, so 700 frequently produced an empty reply.
    DOCUMENT_MAP_MAX_TOKENS = max(256, env_int("DOCUMENT_MAP_MAX_TOKENS", 1400))
    DOCUMENT_MAP_CONCURRENCY = max(1, env_int("DOCUMENT_MAP_CONCURRENCY", 3))
    # chars-per-token used by agent/token_estimate.py (see that module's docstring).
    TOKEN_ESTIMATE_CHARS_PER_TOKEN = float(os.getenv("TOKEN_ESTIMATE_CHARS_PER_TOKEN", "3.0"))
    DOCUMENT_CONTEXT_TIMEOUT = float(os.getenv("DOCUMENT_CONTEXT_TIMEOUT", "20.0"))
    # Agent loop bounds. A turn ends at whichever limit is reached first; the respond step
    # then discloses the limit and answers from the partial evidence.
    AGENT_MAX_ITERATIONS = max(1, env_int("AGENT_MAX_ITERATIONS", 8))
    MAX_EXECUTION_STEPS = max(1, env_int("MAX_EXECUTION_STEPS", 12))
    MAX_EXECUTION_WALL_SECONDS = max(1.0, float(os.getenv("MAX_EXECUTION_WALL_SECONDS", "90")))
    MAX_PARALLEL_STEPS = max(1, env_int("MAX_PARALLEL_STEPS", 4))
    EXECUTION_STEP_TIMEOUT_SECONDS = max(0.1, float(os.getenv("EXECUTION_STEP_TIMEOUT_SECONDS", "30")))
    # Per-goal broadening attempts after an empty or failed result, and per-call
    # argument self-corrections after a validation or grounding rejection.
    AGENT_MAX_REFORMULATIONS = max(0, env_int("AGENT_MAX_REFORMULATIONS", 2))
    AGENT_MAX_ARGUMENT_RETRIES = max(0, env_int("AGENT_MAX_ARGUMENT_RETRIES", 3))
    PROVIDER_MAX_RETRIES = max(0, env_int("PROVIDER_MAX_RETRIES", 2))
    PROVIDER_RETRY_BASE_SECONDS = max(0.0, float(os.getenv("PROVIDER_RETRY_BASE_SECONDS", "0.25")))
    PROVIDER_RETRY_MAX_SECONDS = max(0.0, float(os.getenv("PROVIDER_RETRY_MAX_SECONDS", "2")))
    PROVIDER_CIRCUIT_FAILURE_THRESHOLD = max(1, env_int("PROVIDER_CIRCUIT_FAILURE_THRESHOLD", 4))
    PROVIDER_CIRCUIT_OPEN_SECONDS = max(0.1, float(os.getenv("PROVIDER_CIRCUIT_OPEN_SECONDS", "30")))
    # One agent-model request, including reasoning, must finish within this many seconds.
    PLANNER_TIMEOUT = max(5.0, env_float("PLANNER_TIMEOUT", 60.0))
    LLM_CALL_ATTEMPTS = env_int("LLM_CALL_ATTEMPTS", 3)
    # Comma-separated fallback model IDs tried on the final attempt when the
    # primary model returns empty content. Empty = no fallback.
    LLM_FALLBACK_MODELS = os.getenv("LLM_FALLBACK_MODELS", "").strip()
    # When finish_reason=length, escalate max_tokens on retry up to this cap.
    # Default 8192 gives thinking models enough room for both CoT and answer.
    LLM_LENGTH_RETRY_MAX_TOKENS = env_int("LLM_LENGTH_RETRY_MAX_TOKENS", 8192)
    # Optional reasoning control for answer-generation calls (not the planner).
    # Values: none | off | low | medium | high | "" (empty = provider default / no change).
    # Set to "off" to disable hidden chain-of-thought on thinking models such as
    # qwen3.5-9b routed via OpenRouter, preventing reasoning-budget exhaustion.
    # MODEL_NAME_MEDIUM can also be set to a non-thinking model as an alternative.
    ANSWER_REASONING_MODE = os.getenv("ANSWER_REASONING_MODE", "").strip().lower()
    CONFIRMATION_TTL_SECONDS = max(1, env_int("CONFIRMATION_TTL_SECONDS", 900))
    MAX_DOCUMENT_SELECTION = env_int("MAX_DOCUMENT_SELECTION", 8)

    # RAG
    RAG_SERVICE_URL = os.getenv("RAG_SERVICE_URL", "http://rag:8004")

    # Integrations
    INTEGRATIONS_SERVICE_URL = os.getenv("INTEGRATIONS_SERVICE_URL", "http://integrations:8006")
    USER_SERVICE_URL = os.getenv("USER_SERVICE_URL", "http://user:8005")
    # D9 FIX: RAG_TOP_K default raised from 5 to 8 to match MAX_EVIDENCE_CHUNKS.
    # Previously RAG_TOP_K=5 (default) vs MAX_EVIDENCE_CHUNKS=8 meant the top-K
    # setting was the binding constraint; with env override RAG_TOP_K=10 the top 2
    # results were silently discarded. Aligning defaults prevents silent data loss.
    RAG_TOP_K = int(os.getenv("RAG_TOP_K", "8"))
    RAG_TIMEOUT = float(os.getenv("RAG_TIMEOUT", "3.0"))
    INTERNAL_SECRET = os.getenv("INTERNAL_SECRET", "change-me-internal-secret")
    DEFAULT_TENANT_ID = os.getenv("DEFAULT_TENANT_ID", "default")
    DEFAULT_USER_TIMEZONE = os.getenv("DEFAULT_USER_TIMEZONE", "").strip()

    # Redis (rate limiting)
    REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
    RATE_LIMIT_ENABLED = os.getenv("RATE_LIMIT_ENABLED", "true").lower() == "true"
    # When Redis is unavailable, protected writes are denied (reads still fail open).
    RATE_LIMIT_FAIL_CLOSED_WRITES = env_bool("RATE_LIMIT_FAIL_CLOSED_WRITES", True)

    # Default per-plugin tool call timeout (seconds); individual tools may override
    PLUGIN_CALL_TIMEOUT = int(os.getenv("PLUGIN_CALL_TIMEOUT", "30"))

    # Per-user per-plugin READ tool rate limit (calls/minute). 0 = disabled.
    INTEGRATION_READ_RATE_LIMIT = max(0, env_int("INTEGRATION_READ_RATE_LIMIT", 60))

    # Redis TTL for plugin connectivity status cache (seconds)

    # Maximum characters of a tool result passed to the LLM
    MAX_TOOL_RESULT_LEN = int(os.getenv("MAX_TOOL_RESULT_LEN", "12000"))

    # Total token budget available for assembled context (input to the LLM).
    # Enforced as a hard cross-channel ceiling in ContextBudget.allocate() and
    # as a pre-invocation aggregate check in nodes._fit_to_budget().
    #
    # Formula: CONTEXT_WINDOW - MAX_TOKENS - _PROMPT_OVERHEAD_TOKENS
    #
    # _PROMPT_OVERHEAD_TOKENS = 2100: legacy SYSTEM_PROMPT plus always-on
    # READ contract (P0/P1), HumanMessage framing, untrusted-block wrapper,
    # and safety margin. P2/P3/P8 and source modules are request-scoped; their
    # actual cost is enforced by the existing pre-invocation _fit_to_budget.
    #
    # NOTE: This startup check uses len // 4 and is a necessary but not sufficient
    # condition. The actual pre-invocation enforcement in nodes._fit_to_budget()
    # uses UTF-8 byte length (provably safe upper bound: every BPE token >= 1 byte)
    # and will raise _BudgetExceeded — preventing the LLM call — when the assembled
    # request exceeds the window even after trimming variable content. A final
    # post-assembly recheck is performed after trimming to catch any residual overcount.
    #
    # The fixed READ contract applies to general and tool answer paths. P3/P8
    # and plugin-specific modules are added only for read requests; their full
    # cost is checked by _fit_to_budget before every answer-model invocation.
    # Default CONTEXT_WINDOW=4096 / MAX_TOKENS=1200 leaves 796 tokens for
    # evidence before those request-scoped instructions and safety margins.
    # Minimum viable CONTEXT_WINDOW at the startup-check level is 3301 tokens
    # when MAX_TOKENS=1200; request-level fitting remains authoritative.
    #
    # Operators running large-context models must set CONTEXT_WINDOW to the
    # actual model context window (e.g. CONTEXT_WINDOW=131072 for Nemotron 550B).
    # The startup reserve is conservative; request-level READ modules reduce the
    # evidence/history room further according to the actual composed prompt.
    #
    # Explicit env override MAX_CONTEXT_BUDGET=N: capped to the derived available
    # value so it cannot exceed the context window. Set to 0 to use derivation.
    _PROMPT_OVERHEAD_TOKENS = 2100
    _raw_available = (
        int(os.getenv("CONTEXT_WINDOW", "131072"))
        - int(os.getenv("MAX_TOKENS", "2048"))
        - _PROMPT_OVERHEAD_TOKENS
    )
    if _raw_available < 1:
        raise ValueError(
            f"Context window configuration leaves no room for evidence. "
            f"CONTEXT_WINDOW={os.getenv('CONTEXT_WINDOW', '4096')} "
            f"MAX_TOKENS={os.getenv('MAX_TOKENS', '1200')} "
            f"overhead={_PROMPT_OVERHEAD_TOKENS} (SYSTEM_PROMPT + P0/P1 + framing): "
            f"available={_raw_available}. "
            f"Set CONTEXT_WINDOW >= {int(os.getenv('MAX_TOKENS', '1200')) + _PROMPT_OVERHEAD_TOKENS + 1} "
            f"or reduce MAX_TOKENS."
        )
    # LLM_LENGTH_RETRY_MAX_TOKENS must not exceed CONTEXT_WINDOW (leave at least
    # _PROMPT_OVERHEAD_TOKENS for input). Clamp silently at startup so operators
    # get a working service even with an oversized value.
    _length_retry_cap = env_int("LLM_LENGTH_RETRY_MAX_TOKENS", 8192)
    _cw = int(os.getenv("CONTEXT_WINDOW", "131072"))
    if _length_retry_cap >= _cw:
        import logging as _logging
        _logging.getLogger(__name__).warning(
            "LLM_LENGTH_RETRY_MAX_TOKENS=%d >= CONTEXT_WINDOW=%d; "
            "clamping to %d.",
            _length_retry_cap, _cw, max(1, _cw - _PROMPT_OVERHEAD_TOKENS - 1),
        )
    _explicit = env_int("MAX_CONTEXT_BUDGET", 0)
    MAX_CONTEXT_BUDGET = min(_explicit, _raw_available) if _explicit > 0 else _raw_available

    # Leave room for planner input: the completion budget must not consume the window.
    if CONTEXT_WINDOW - PLANNER_MAX_TOKENS < 1:
        raise ValueError(
            f"CONTEXT_WINDOW={CONTEXT_WINDOW} - PLANNER_MAX_TOKENS={PLANNER_MAX_TOKENS} "
            "leaves no room for agent input. Reduce PLANNER_MAX_TOKENS or increase CONTEXT_WINDOW."
        )

    # Known context window limits for configured models (documented, not runtime-verified).
    # No provider API returns the actual context window at request time.
    # Operators must set CONTEXT_WINDOW to match the active model.
    # Emit a startup warning if CONTEXT_WINDOW exceeds the known limit.
    _KNOWN_CONTEXT_LIMITS: dict[str, int] = {
        "gpt-4o-mini": 128000,
        "gpt-4o": 128000,
        "gpt-4": 8192,
        "gpt-3.5-turbo": 16385,
        "nvidia/nemotron-3-ultra-550b-a55b:free": 131072,
        "nvidia/nemotron-3.5-super-vl:free": 131072,
        "qwen/qwen3.5-9b": 131072,
        "openai/gpt-oss-120b": 131072,
        "llama3.2:1b": 131072,
        "llama3.2:3b": 131072,
        # Qwen3.5-4B: documented context window is 32 768 tokens.
        # Operators must set CONTEXT_WINDOW<=32768 when using this model.
        "qwen3.5:4b": 32768,
    }
    _context_window_value = int(os.getenv("CONTEXT_WINDOW", "4096"))
    _auto_router_enabled = env_bool("AUTO_ROUTER_ENABLED", False)
    if _auto_router_enabled:
        # Only the tier deployments can be selected when Auto Router is enabled.
        # Do not reject startup because the legacy MODEL_NAME has a smaller
        # context window when that model is not part of the active route set.
        _legacy_model = os.getenv("MODEL_NAME", "nvidia/nemotron-3-ultra-550b-a55b:free")
        _configured_model_names = [
            ("MODEL_NAME_SIMPLE", os.getenv("MODEL_NAME_SIMPLE") or _legacy_model),
            ("MODEL_NAME_MEDIUM", os.getenv("MODEL_NAME_MEDIUM") or _legacy_model),
            ("MODEL_NAME_COMPLEX", os.getenv("MODEL_NAME_COMPLEX") or _legacy_model),
        ]
    else:
        _configured_model_names = [
            ("MODEL_NAME", os.getenv("MODEL_NAME", "nvidia/nemotron-3-ultra-550b-a55b:free")),
        ]

    _seen_context_models: set[str] = set()
    for _model_env, _configured_model in _configured_model_names:
        _model_key = str(_configured_model or "").strip()
        for _provider_prefix in ("openrouter/", "openai/", "ollama_chat/", "ollama/"):
            if _model_key.startswith(_provider_prefix):
                _model_key = _model_key[len(_provider_prefix):]
                break
        if not _model_key or _model_key in _seen_context_models:
            continue
        _seen_context_models.add(_model_key)
        _known_limit = _KNOWN_CONTEXT_LIMITS.get(_model_key)
        if _known_limit is not None and _context_window_value > _known_limit:
            raise ValueError(
                f"CONTEXT_WINDOW={_context_window_value} exceeds the documented context "
                f"limit of {_known_limit} tokens for {_model_env}='{_configured_model}'. "
                f"Set CONTEXT_WINDOW<={_known_limit}. The shared CONTEXT_WINDOW must fit "
                "the smallest configured Auto Router tier model. If the model has a newer "
                "or custom context limit, update _KNOWN_CONTEXT_LIMITS accordingly."
            )
        if _known_limit is None:
            # Unknown model: warn rather than fail. Runtime token-budget guards
            # continue to use the configured shared CONTEXT_WINDOW.
            import logging as _logging
            _logging.getLogger(__name__).warning(
                "%s='%s' is not in _KNOWN_CONTEXT_LIMITS; CONTEXT_WINDOW=%s will be "
                "used as-is. Set CONTEXT_WINDOW no higher than the smallest model "
                "window in the configured Auto Router tiers.",
                _model_env, _configured_model, _context_window_value,
            )

    # Validate LLM_PROVIDER at import time so an unsupported provider is
    # rejected before any request is served. warmup() swallows exceptions,
    # so a runtime-only check in get_llm() would not surface until the first
    # real provider call. The three supported values match llm_factory.get_llm().
    _SUPPORTED_PROVIDERS = {"openai", "openrouter", "ollama"}
    _configured_provider = os.getenv("LLM_PROVIDER", "openrouter").strip().lower()
    if _configured_provider not in _SUPPORTED_PROVIDERS:
        raise ValueError(
            f"LLM_PROVIDER='{_configured_provider}' is not supported. "
            f"Supported providers: {sorted(_SUPPORTED_PROVIDERS)}. "
            "Set LLM_PROVIDER to one of the supported values in .env."
        )

    # Production-only: CONTEXT_WINDOW must be at least 8192 so the agent has
    # a usable evidence budget. Values below this produce near-empty context
    # windows after system prompt and output reserve are subtracted.
    _is_prod = os.getenv("DEVELOP", "false").lower() != "true"
    if _is_prod and int(os.getenv("CONTEXT_WINDOW", "131072")) < 8192:
        raise ValueError(
            f"CONTEXT_WINDOW={os.getenv('CONTEXT_WINDOW')} is too small for production. "
            "Set CONTEXT_WINDOW >= 8192 (recommended: match the actual model context window)."
        )
    # INTERNAL_SECRET must not be a placeholder in production.
    # In development (DEVELOP=true) a warning is emitted; in production startup is aborted.
    _internal_secret = os.getenv("INTERNAL_SECRET", "change-me-internal-secret")
    _internal_secret_placeholders = {
        "change-me-internal-secret", "", "secret", "changeme", "change-me-in-production",
    }
    _internal_secret_unsafe = (
        not _internal_secret.strip()
        or _internal_secret.strip().casefold() in _internal_secret_placeholders
    )
    if _internal_secret_unsafe:
        if os.getenv("DEVELOP", "false").lower() == "true":
            import logging as _logging
            _logging.getLogger(__name__).warning(
                "INTERNAL_SECRET is set to a known placeholder value. "
                "Set a unique high-entropy value before any shared or production deployment."
            )
        else:
            raise ValueError(
                "INTERNAL_SECRET must be set to a unique, non-placeholder value in production. "
                "Set INTERNAL_SECRET to a high-entropy random string in your environment."
            )
        
    # Exchange names (used as destination/source in acall_service)
    EXCHANGE_REST_API     = "wl_rest_api_exchange"
    EXCHANGE_USER         = "wl_user_exchange"
    EXCHANGE_SESSION      = "wl_session_exchange"
    EXCHANGE_CHAT         = "wl_chat_exchange"
    EXCHANGE_RAG          = "wl_rag_exchange"
    EXCHANGE_INTEGRATIONS = "wl_integrations_exchange"
    EXCHANGE_NOTIFY       = "wl_notify_exchange"


