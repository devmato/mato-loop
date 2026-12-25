import json
from dataclasses import replace
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError
from tool_helpers import _context

from mato_loop_backend.agent.media_prompt_profiles import with_media_prompt_profiles
from mato_loop_backend.auth.credentials import CredentialCipher
from mato_loop_backend.permissions.policy import PermissionDecision
from mato_loop_backend.providers.base import ToolCall, VideoGenerationRequest, VideoPending
from mato_loop_backend.providers.media import MediaService, ResolvedMediaModel
from mato_loop_backend.providers.minimax import video as minimax_video
from mato_loop_backend.providers.minimax.models import OPENAI_BASE_URL
from mato_loop_backend.settings import AiSettings, ModelCapability, ToolExecutionPolicy
from mato_loop_backend.settings.models import LlmProviderConfig, ModelConfig
from mato_loop_backend.tools import access, executor, media
from mato_loop_backend.tools.catalog import effective_tool_capabilities, tool_registry


@pytest.fixture
def video(tmp_path, monkeypatch):
    context = _context(tmp_path, ToolCall("video", "generate_video", {"prompt": "Snow falls"}))
    context.db.scalar.return_value = None
    provider = LlmProviderConfig(
        name="Video", adapter_type="openai-compatible", config={"base_url": OPENAI_BASE_URL},
        credential_id=uuid4(),
    )
    model = ModelConfig(
        provider_id=provider.id, model_id="MiniMax-H3", capabilities={ModelCapability.VIDEO_GENERATION},
    )
    ai = AiSettings(providers=[provider], models=[model], video_generation_model_id=model.id)
    target = ResolvedMediaModel(provider, model, OPENAI_BASE_URL, "unused")
    tools = context.tool_settings
    monkeypatch.setattr(executor, "load_agent_profile_tools", AsyncMock(return_value=(tools, None)))
    monkeypatch.setattr(executor, "load_effective_ai", AsyncMock(return_value=ai))
    monkeypatch.setattr(access, "profile_tool_settings", AsyncMock(return_value=tools))
    monkeypatch.setattr(MediaService, "resolve_model", AsyncMock(return_value=target))
    generate = AsyncMock(return_value=(b"video", {}))
    monkeypatch.setattr(minimax_video, "generate_video", generate)
    return context, ai, generate


@pytest.mark.parametrize("extra", [
    {"duration": 3}, {"duration": 16}, {"resolution": "4K"}, {"task_id": "other"},
    {"first_frame": {"attachment_id": str(uuid4())}},
])
def test_video_rejects_unsupported_or_unscoped_inputs(extra):
    with pytest.raises(ValidationError):
        media.GENERATE_VIDEO.validate_arguments({"prompt": "Snow falls", **extra})


async def test_video_authorizes_both_frames_and_only_sends_bytes(video):
    context, ai, generate = video
    context.tool_settings.private_permission_preset = "ask_all"
    first, last = media._qr_code_png("first"), media._qr_code_png("last")
    context.root_files.create_file("session", "first.png", BytesIO(first), max_bytes=len(first))
    context.execution_client = SimpleNamespace(
        agent_id=uuid4(), current_directory="/work", read_bytes=AsyncMock(return_value=last),
    )
    context.tool_call.arguments.update(
        first_frame={"root": "files", "path": "first.png"},
        last_frame={"root": "computer", "path": "last.png"},
    )
    result = await tool_registry.execute(context.tool_call, context)

    requests = [item.args[0] for item in context.ask_handler.await_args_list if not item.kwargs.get("check_only")]
    assert [item.capability for item in requests] == ["session.files.read", "filesystem.read", "media.generate.video"]
    scope = json.loads(requests[-1].resource_scope)
    assert scope["modelId"] == str(ai.video_generation_model_id)
    assert scope["sourceFiles"][1]["executionAgentId"] == str(context.execution_client.agent_id)
    generate.assert_awaited_once()
    assert generate.await_args.kwargs["request"] == VideoGenerationRequest(
        prompt="Snow falls", duration=5, resolution="768P", aspect_ratio="16:9", timeout=900,
        generate_audio=False, first_frame=(first, "image/png"), last_frame=(last, "image/png"),
    )
    assert MediaService.resolve_model.await_count == 2
    assert result.attachments[0].kind == "video"
    assert result.attachments[0].metadata["sourceFiles"] == scope["sourceFiles"]


@pytest.mark.parametrize("revoked", ["file", "policy", "target", "credential"])
async def test_video_rechecks_permissions_and_target_after_approval(video, revoked):
    context, ai, generate = video
    context.tool_settings.private_permission_preset = "ask_all"
    context.tool_call.arguments["last_frame"] = {"root": "files", "path": "last.png"}
    data = media._qr_code_png("frame")
    context.root_files.create_file("session", "last.png", BytesIO(data), max_bytes=len(data))
    offered = tool_registry.effective(
        context.integration_settings, tool_settings=context.tool_settings,
        tool_capabilities=effective_tool_capabilities(context.tool_settings, {ModelCapability.VIDEO_GENERATION}),
    ).only("generate_video")
    bound = with_media_prompt_profiles(offered, ai, active_model_id=uuid4())
    assert bound.tools["generate_video"].selected_options["media_model_id"] == str(ai.video_generation_model_id)

    async def approve(request, *, check_only=False):
        if request.capability == "media.generate.video":
            if revoked == "policy":
                context.tool_settings.permissions.policies[request.capability] = ToolExecutionPolicy.DISABLED
            if revoked == "target":
                target = MediaService.resolve_model.return_value
                MediaService.resolve_model.return_value = replace(target, model=target.model.model_copy(update={"id": uuid4()}))
            if revoked == "credential":
                target = MediaService.resolve_model.return_value
                provider = target.provider.model_copy(update={"credential_id": uuid4()})
                MediaService.resolve_model.return_value = replace(target, provider=provider)
        if revoked == "file" and check_only:
            return PermissionDecision.DENY
        return PermissionDecision.ALLOW

    context.ask_handler = approve
    result = await bound.execute(context.tool_call, context)
    assert result.metadata["errorCode"] == ("permission.denied" if revoked == "file" else "tool.unavailable")
    generate.assert_not_awaited()


async def test_pending_video_resumes_only_in_same_session_with_same_inputs(video, tmp_path, monkeypatch):
    context, _, generate = video
    monkeypatch.setattr(media, "CredentialCipher", lambda: CredentialCipher(tmp_path / "test.key"))
    generate.side_effect = [VideoPending("provider-task-id"), generate.return_value]
    pending = await tool_registry.execute(context.tool_call, context)
    assert "provider-task-id" not in pending.content
    ref = json.loads(pending.content)["resume_ref"]
    call = context.tool_call
    call.arguments["resume_ref"] = "provider-task-id"
    assert (await tool_registry.execute(call, context)).is_error
    call.arguments["resume_ref"] = ref
    call.arguments["duration"] = 8
    assert (await tool_registry.execute(call, context)).is_error
    call.arguments.pop("duration")
    other = _context(tmp_path, call)
    other.session.user_id = context.session.user_id
    assert (await tool_registry.execute(call, other)).is_error
    result = await tool_registry.execute(call, context)
    assert not result.is_error
    assert [item.kwargs["task_id"] for item in generate.await_args_list] == [None, "provider-task-id"]
