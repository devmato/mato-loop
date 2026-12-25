from typing import NamedTuple

from mato_loop_backend.settings.models import LlmProviderConfig, ModelCapability

API_HOST = "api.minimax.io"
API_ORIGIN = f"https://{API_HOST}"
OPENAI_BASE_URL = f"{API_ORIGIN}/v1"
MINIMAX_URLS = frozenset({OPENAI_BASE_URL, f"{API_ORIGIN}/anthropic/v1"})
M4_MODELS = ("MiniMax-M4", "MiniMax-M4-Highspeed")
M4_MAX_OUTPUT = 256_000
EFFORT_MODELS = (*M4_MODELS, "MiniMax-M3.1-Flash")
IMAGE_TIMEOUT = 600


class VideoLimits(NamedTuple):
    resolutions: tuple[str, ...]
    min_seconds: int = 4
    prompt_chars: int = 7_000


VIDEO_MODELS = {
    "MiniMax-H3": VideoLimits(("480P", "768P", "2K")),
    "MiniMax-H3-Highspeed": VideoLimits(("480P", "768P")),
    "MiniMax-H3-Lite": VideoLimits(("480P", "768P")),
    "MiniMax-H3-Max": VideoLimits(("480P", "768P", "1080P"), min_seconds=5, prompt_chars=50_000),
}
_IMAGE_CAPABILITIES = frozenset({ModelCapability.IMAGE_GENERATION, ModelCapability.IMAGE_EDITING})
MEDIA_MODELS = {
    "MiniMax-H3-Image": _IMAGE_CAPABILITIES,
    "MiniMax-H3-Image-Highspeed": _IMAGE_CAPABILITIES,
    **dict.fromkeys(VIDEO_MODELS, frozenset({ModelCapability.VIDEO_GENERATION})),
}


def is_minimax(provider: LlmProviderConfig) -> bool:
    # Never infer the credential destination from a display name or a model ID.
    return (
        provider.adapter_type == "openai-compatible"
        and str(provider.config.get("base_url") or "").rstrip("/") in MINIMAX_URLS
    )


def same_account_endpoint(provider: LlmProviderConfig, new_url: str | None) -> bool:
    return new_url in MINIMAX_URLS and is_minimax(provider)
