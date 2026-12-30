"""Models a Claude subscription can use through Claude Code (provider type claude_code).

The list comes from Claude Code itself: the runner asks it which models the login may
use, and a worker caches the answer in Redis. DEFAULT_MODELS is shown until then (the
runner is off, or not signed in). Full model ids only (an alias such as "opus" can move
to another model, which would silently change a session's cache). The user can still
add other ids by hand under Settings > Providers & Models.

What the runner passes to Claude Code is text and images, so "pdf" is off: PDFs are
sent as extracted text, like for other models without native PDF support.
"""

import re

from app import claude_runner_client
from app.providers.base import DiscoveredModel

_CAPS = {
    "chat": True,
    "streaming": True,
    "tools": True,
    "vision": True,
    "pdf": False,
    "reasoning": True,
    "structured_output": False,
    "embeddings": False,
}

DEFAULT_MODELS = ["claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5", "claude-fable-5-2"]

# Claude Code doesn't say how large a model's context is. Every current one has these
# limits; the user can change them on the model.
CONTEXT_WINDOW = 1_000_000
MAX_OUTPUT = 128_000

# claude-opus-5-6, claude-sonnet-5, claude-haiku-4-5-20251001
_ID = re.compile(r"claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?")


def display_name(key: str) -> str:
    match = _ID.fullmatch(key)
    if match is None:
        return f"{key} (subscription)"
    family, major, minor = match.groups()
    version = f"{major}.{minor}" if minor else major
    return f"Claude {family.capitalize()} {version} (subscription)"


async def subscription_models() -> list[DiscoveredModel]:
    """What Claude Code offers now (cached by a worker), else the built-in list."""
    keys = await claude_runner_client.read_cached_models() or DEFAULT_MODELS
    return [
        DiscoveredModel(
            model_key=key,
            display_name=display_name(key),
            capabilities=dict(_CAPS),
            context_window=CONTEXT_WINDOW,
            max_output=MAX_OUTPUT,
        )
        for key in keys
    ]
