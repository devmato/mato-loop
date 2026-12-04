from __future__ import annotations

from dataclasses import replace
from uuid import UUID

from mato_loop_backend.agent.audio_analysis import resolve_audio_target
from mato_loop_backend.providers.codex.oauth import CODEX_IMAGE_MODEL_ID
from mato_loop_backend.providers.media import resolve_media_target
from mato_loop_backend.settings import AiSettings
from mato_loop_backend.settings.models import ModelCapability
from mato_loop_backend.tools.registry import EffectiveToolSet

GPT_IMAGE_2_GENERATE_INSTRUCTIONS = (
    "GPT Image 2 generation prompt contract: Write prompt in clear English unless the user "
    "explicitly provides an exact prompt in another language. Copy exact prompts verbatim without "
    "translation or expansion. Preserve quoted visible text and proper names exactly. Otherwise write "
    "a clean standalone visual brief in this order when relevant: intended output and use; scene and "
    "background; subject and action; key details; composition and viewpoint; lighting, color, and "
    "style; exact visible text; constraints. Use short labeled lines for complex requests. Add only "
    "practical detail that supports the user's intent; do not invent subjects, branding, slogans, "
    "story elements, or arbitrary placement."
)
GPT_IMAGE_2_EDIT_INSTRUCTIONS = (
    "GPT Image 2 editing prompt contract: Write prompt in clear English unless the user explicitly "
    "provides an exact prompt in another language. Copy exact prompts verbatim without translation "
    "or expansion, and preserve quoted visible text and proper names exactly. For every other edit, "
    "put the base edit target first in images using root and path, and write a short labeled contract with "
    "Operation, Inputs, Requested change, Preserve, and Avoid. For a localized edit, Operation must "
    "begin: 'EDIT Image 1. Image 1 is the base canvas and must remain the same scene.' Name every "
    "input by image order and role. Treat additional images only as their stated references; do "
    "not copy their background, framing, or unrelated content. Describe the requested delta and its "
    "object or region before anything else; do not redescribe the whole scene. Preserve the original "
    "canvas, aspect ratio, crop, framing, camera position and angle, lens perspective, horizon, depth "
    "of field, subject scale, object positions, lighting, color treatment, identity, pose, expression, "
    "existing text, and unrelated objects unless explicitly changed. Do not zoom, pan, rotate, "
    "reframe, extend, recrop, redesign, restyle, add an alternate scene, or add unrelated people, "
    "props, text, logos, or watermarks. Allow only minimal nearby shadow, reflection, and occlusion "
    "changes needed to integrate the requested edit. Use only applicable invariants and never "
    "contradict an explicitly requested change. For an intentional global transformation, state that "
    "change explicitly and preserve all unrequested structure and identity."
)
Z_IMAGE_TURBO_GENERATE_INSTRUCTIONS = (
    "Z-Image Turbo: write a fluent English scene description, not tags. Copy an explicit prompt "
    "verbatim; preserve quoted text and proper names. Do not add negative-prompt syntax or generation "
    "parameters."
)

QWEN_IMAGE_TURBO_GENERATE_INSTRUCTIONS = (
    "Qwen-Image-2.1-Turbo generation: Copy a user-specified exact prompt verbatim. Otherwise write "
    "a coherent English description of the finished image, not instructions to a renderer or a tag list. "
    "Specify the medium, subject, spatial arrangement, relevant materials, lighting and style. "
    "Match detail to the request; do not invent subjects, branding, captions or unrelated elements, "
    "and do not pad to a fixed length. Preserve requested visible text character for character in "
    "its original language, enclosed in double quotes. Avoid quality slogans such as masterpiece "
    "or 8K. Keep dimensions and sampling settings out of prompt prose; use supported tool fields "
    "for explicit size requests and otherwise leave sampling settings unset."
)
QWEN_IMAGE_TURBO_EDIT_INSTRUCTIONS = (
    "Qwen-Image-2.1-Turbo editing: Copy a user-specified exact prompt verbatim. Otherwise inspect "
    "the referenced images before describing visible details, and write a precise English editing "
    "instruction beginning with the requested operation. For an in-place edit, put the base canvas "
    "first in images. For multiple inputs use <image1>, <image2>, etc. in upload order, explicitly "
    "naming each input's role and what to transfer; for a single input say the image without tags. "
    "Describe the requested change concretely and affirmatively. Preserve unrelated content, "
    "identity, framing and lighting with one concise clause rather than redescribing their appearance. "
    "For identity references point to the supplied image instead of inventing facial features. "
    "Distinguish changing this picture from creating a new composition from references; do not "
    "lock the original composition when the user requests a new one. Preserve exact visible text "
    "and its language unless changing it is requested. Add no unrequested cleanup or enhancements. "
    "Keep sampling settings and pixel dimensions out of prompt prose."
)

_TOOL_CAPABILITIES = {
    # Profiles describe downstream image models, not the active chat model.
    "generate_image": ModelCapability.IMAGE_GENERATION,
    "edit_image": ModelCapability.IMAGE_EDITING,
}
_PROFILES = {
    ("openai-codex", CODEX_IMAGE_MODEL_ID, "generate_image"): (
        GPT_IMAGE_2_GENERATE_INSTRUCTIONS
    ),
    ("openai-codex", CODEX_IMAGE_MODEL_ID, "edit_image"): (
        GPT_IMAGE_2_EDIT_INSTRUCTIONS
    ),
    ("lemonade", "Z-Image-Turbo", "generate_image"): (
        Z_IMAGE_TURBO_GENERATE_INSTRUCTIONS
    ),
    ("openai-compatible", "Qwen-Image-2.1-Turbo", "generate_image"): (
        QWEN_IMAGE_TURBO_GENERATE_INSTRUCTIONS
    ),
    ("openai-compatible", "Qwen-Image-2.1-Turbo", "edit_image"): (
        QWEN_IMAGE_TURBO_EDIT_INSTRUCTIONS
    ),
}


def with_media_prompt_profiles(
    toolset: EffectiveToolSet,
    settings: AiSettings,
    *,
    active_model_id: UUID,
) -> EffectiveToolSet:
    tools = dict(toolset.tools)
    instructions = []
    if "analyze_audio" in tools:
        modes = []
        if resolve_audio_target(settings, active_model_id=active_model_id, speech=True):
            modes.append("speech (transcript only, no sound or music assessment)")
        if resolve_audio_target(settings, active_model_id=active_model_id):
            modes.append("overview and fine_grained (native audio input)")
        instructions.append("analyze_audio available modes: " + ("; ".join(modes) or "none") + ".")
    for tool_name, capability in _TOOL_CAPABILITIES.items():
        tool = tools.get(tool_name)
        if tool is None:
            continue
        target = resolve_media_target(
            settings, capability, active_model_id=active_model_id
        )
        if target is None:
            continue
        provider, model = target
        tools[tool_name] = replace(
            tool,
            selected_options={
                **tool.selected_options,
                "media_provider_id": str(provider.id),
                "media_model_id": str(model.id),
                "media_adapter_type": provider.adapter_type,
                "media_provider_model_id": model.model_id,
            },
        )
        profile = _PROFILES.get(
            (provider.adapter_type, model.model_id, tool_name)
        )
        if profile is not None:
            instructions.append(profile)
    return EffectiveToolSet(
        toolset.registry,
        tools,
        toolset.prompt_fragments + tuple(instructions),
    )
