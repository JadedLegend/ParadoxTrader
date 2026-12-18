"""The RelayAI route beside OpenRouter (docs/specs/RELAY_ROUTE.md).

A model named ``relayai/<model>`` is sent to the relay; every other name goes to
OpenRouter. The relay bills a prepaid allowance in its own units, so its
requests are frozen with $0 prices: they never count against the dollar budget,
and their actual cost is recorded as unknown.
"""

PREFIX = "relayai/"
CHAT_URL = "https://ru.cheapvibecode.ru/v1/chat/completions"
MODELS_URL = "https://ru.cheapvibecode.ru/v1/models"
SECRET_SLOT = "relayai"

# Context and output limits per relay model, from the relay's own client setup
# (Pi's models.json, 2026-12-17). Used only when a day run is prepared: a stored
# run is checked against its frozen rows, so a model dropped here later never
# breaks an old run.
MODELS = {
    "gpt-6.3-astra": (1050000, 128000),
    "gpt-6.2-astra": (1050000, 128000),
    "gpt-6.2-sol": (1050000, 128000),
    "gpt-6-astra": (1050000, 128000),
    "gpt-6.1-sol": (1050000, 128000),
    "gpt-6.1-terra": (1050000, 128000),
    "gpt-6-sol": (1050000, 128000),
    "gpt-6-luna": (1050000, 128000),
    "gpt-5.6-luna": (1050000, 128000),
    "claude-fable-5-2": (1000000, 128000),
    "claude-fable-5-1": (1000000, 128000),
    "claude-fable-5": (1000000, 128000),
    "claude-opus-5-5": (1000000, 128000),
    "claude-opus-5": (1000000, 128000),
    "claude-opus-4-8": (1000000, 128000),
    "claude-opus-4-7": (1000000, 128000),
    "claude-opus-4-6": (200000, 128000),
    "claude-sonnet-5-5": (1000000, 128000),
    "claude-sonnet-5": (1000000, 64000),
    "claude-sonnet-4-6": (200000, 64000),
    "claude-haiku-5-5": (1000000, 128000),
    "claude-haiku-4-5": (200000, 64000),
    "gemini-4-hydrogen": (1048576, 262144),
    "gemini-4-neon": (1048576, 262144),
    "gemini-3.8-flash": (1048576, 65536),
    "gemini-3.1-pro": (1048576, 65536),
    "glm-5.4": (1048576, 131072),
    "glm-5.3": (1048576, 131072),
    "glm-5.3-flash": (1048576, 131072),
    "grok-4.7": (500000, 16384),
    "grok-4.6": (500000, 16384),
    "grok-4.5": (500000, 16384),
    "composer-2.5-fast": (200000, 16384),
    "qwen3.8-max": (1000000, 131072),
    "qwen3.8-flash": (1000000, 131072),
    "kimi-k3.1-pro": (1048576, 1048576),
    "kimi-k3": (1000000, 131072),
    "kimi-k2.8-preview": (1048576, 16384),
    "hy4": (1024000, 64000),
    "hy4-flash": (1024000, 64000),
    "deepseek-v4-pro-0813": (1048576, 65536),
    "deepseek-v4.1-flash-1214": (1048576, 393216),
    "deepseek-v4.1-flash-1017-abliterated": (320000, 131072),
    "deepseek-v4-flash-0731": (1048576, 128000),
    "nemotron-3-ultra": (1000000, 65536),
    "nemotron-3.5-super-vl": (1048576, 131072),
    "nemotron-3.5-lightning": (262144, 128000),
    "minimax-m4": (1000000, 131072),
    "minimax-m3.1-flash": (1000000, 16384),
    "step-5": (1000000, 65536),
    "mimo-v2.6-pro": (1000000, 131072),
    "mimo-v2.6-flash": (1000000, 131072),
    "muse-ember": (320000, 131072),
}


def is_relay(model):
    return isinstance(model, str) and model.startswith(PREFIX)


def bare(model):
    """The name the relay knows a model by."""
    return model[len(PREFIX):]


def catalog_rows(selected):
    """Catalog rows, in OpenRouter's API shape, for the selected relay models.

    A model not in the table is left out, so preparing fails with
    ``selected_model_absent`` instead of guessing its limits.
    """
    rows = []
    for model in sorted({m for m in selected if is_relay(m)}):
        limits = MODELS.get(bare(model))
        if limits is None:
            continue
        rows.append({"id": model, "context_length": limits[0], "max_completion_tokens": limits[1],
                     # The internal contract names the output cap max_tokens; the relay
                     # request itself sends max_completion_tokens.
                     "supported_parameters": ["max_tokens"],
                     "pricing": {"prompt": "0", "completion": "0", "request": "0"}})
    return rows


def keys_ready(models, openrouter_key, relay_key):
    """True when every route the chosen models use has its key.

    ``models`` is an iterable of model ids (None entries are ignored). With no
    model known yet, either key is enough, as before this route existed.
    """
    chosen = [m for m in models if m]
    if not chosen:
        return openrouter_key is not None or relay_key is not None
    if any(is_relay(m) for m in chosen) and relay_key is None:
        return False
    return all(is_relay(m) for m in chosen) or openrouter_key is not None
