"""Turn-local context snapshots authorized when first captured."""

from mato_loop_backend.agent.context import ContextHistory, ContextManager
from mato_loop_backend.permissions.policy import PermissionDecision
from mato_loop_backend.sessions.context_access import context_session_permission
from mato_loop_backend.sessions.context_state import session_context_state
from mato_loop_backend.settings import SettingsStore
from mato_loop_backend.settings.session_profiles import SessionProfileSnapshot


def assistant_context_mode(session, profile):
    return SessionProfileSnapshot.model_validate(session.session_profile or {}).assistant_context or profile.assistant_context


async def assistant_session_id(db, user_id):
    from mato_loop_backend.assistant import AssistantSettings

    settings = await SettingsStore.load_optional(db, AssistantSettings, user_id=user_id)
    return settings.session_id if settings is not None else None


async def prepare_session_contexts(db, session, history: ContextHistory, *, run_id, profile, trust_level, authorize, turn_metadata,
                                   include_workspace=False):
    current = history.current_user
    if current is None:
        return {}
    observation = None
    if "sessionContext" not in (current.provider_data or {}).get("_matoloop", {}):
        sources = []
        targets = [session.id]
        if assistant_context_mode(session, profile) == "automatic":
            target = await assistant_session_id(db, session.user_id)
            if target is not None and target not in targets:
                targets.append(target)
        for target_id in targets:
            target, permission = await context_session_permission(db, session, target_id, trust_level)
            if target is None or await authorize(permission) != PermissionDecision.ALLOW:
                continue
            state = session_context_state(target)
            if state.blocks:
                sources.append({"sessionId": str(target.id), "state": state.model_dump(mode="json")})
        observation = current, {"runId": str(run_id), "sources": sources}
    return ContextManager.session_contexts(history.retained_users(), turn_metadata,
                                           include_workspace=include_workspace, observation=observation)
