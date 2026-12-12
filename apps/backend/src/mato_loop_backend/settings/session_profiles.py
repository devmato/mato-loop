from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, model_validator

from mato_loop_backend.sessions.context_state import SessionContextState
from mato_loop_backend.settings.models import (
    BUILD_PROFILE_ID,
    GENERAL_PROFILE_ID,
    INTERACTIVE_PROFILE_ID,
    PLAN_PROFILE_ID,
    SYSADMIN_PROFILE_ID,
    ChatModelOverride,
    SettingsDocument,
    SettingsScope,
)

DEFAULT_TEMPLATE_ID = UUID("00000000-0000-4000-8000-000000000101")
CODING_TEMPLATE_ID = UUID("00000000-0000-4000-8000-000000000102")


class SessionProfileConfig(BaseModel):
    model_config = ChatModelOverride.model_config
    agent_ids: list[UUID] | None = Field(default=None, min_length=1)
    keyboard_agent_ids: list[UUID] | None = None
    agent_models: dict[UUID, ChatModelOverride] = Field(default_factory=dict)
    worktrees_enabled: bool = False
    assistant_context: Literal["disabled", "on_demand", "automatic"] | None = None

    @model_validator(mode="before")
    @classmethod
    def discard_legacy_message_size(cls, data):
        # Older profiles and templates stored what is now a user preference.
        if isinstance(data, dict) and ("message_size" in data or "messageSize" in data):
            return {key: value for key, value in data.items() if key not in {"message_size", "messageSize"}}
        return data

    @model_validator(mode="after")
    def validate_agents(self):
        if self.agent_ids is not None and (len(set(self.agent_ids)) != len(self.agent_ids) or set(self.agent_models) - set(self.agent_ids)):
            raise ValueError("agent overrides must reference unique selected agents")
        if self.keyboard_agent_ids is not None:
            keyboard_agents = set(self.keyboard_agent_ids)
            if len(keyboard_agents) != len(self.keyboard_agent_ids) or keyboard_agents - set(self.agent_ids or []):
                raise ValueError("keyboard switching must reference unique selected agents")
        return self


class SessionProfileSnapshot(SessionProfileConfig):
    template_id: UUID | None = None
    context_state: SessionContextState = Field(default_factory=SessionContextState)
    model_reselection_agent_ids: list[UUID] = Field(default_factory=list, exclude_if=lambda value: not value)


class SessionTemplate(SessionProfileConfig, ChatModelOverride):
    id: UUID = Field(default_factory=uuid4)
    name: str = Field(min_length=1, max_length=80)
    agent_ids: list[UUID] = Field(min_length=1)
    start_agent_id: UUID
    memory_mode: Literal["full", "read_only", "on_demand", "disabled"] = "full"

    def snapshot(self) -> SessionProfileSnapshot:
        return SessionProfileSnapshot(template_id=self.id, agent_ids=self.agent_ids, keyboard_agent_ids=self.keyboard_agent_ids, agent_models=self.agent_models, worktrees_enabled=self.worktrees_enabled, assistant_context=self.assistant_context).model_copy(deep=True)

    @model_validator(mode="after")
    def validate_start(self):
        if self.start_agent_id not in self.agent_ids:
            raise ValueError("the start agent must be selected")
        if self.id == CODING_TEMPLATE_ID:
            # Backfill missing defaults without overriding saved choices.
            if "memory_mode" not in self.model_fields_set:
                self.memory_mode = "on_demand"
            if "worktrees_enabled" not in self.model_fields_set:
                self.worktrees_enabled = True
            if "keyboard_agent_ids" not in self.model_fields_set and {PLAN_PROFILE_ID, BUILD_PROFILE_ID}.issubset(self.agent_ids):
                self.keyboard_agent_ids = [PLAN_PROFILE_ID, BUILD_PROFILE_ID]
        return self


class SessionTemplatesSettings(SettingsDocument):
    settings_key = "session-templates"
    personal_settings_enabled: bool = True
    templates: list[SessionTemplate] = Field(default_factory=lambda: [
        SessionTemplate(id=DEFAULT_TEMPLATE_ID, name="Default", agent_ids=[GENERAL_PROFILE_ID, SYSADMIN_PROFILE_ID], start_agent_id=GENERAL_PROFILE_ID),
        SessionTemplate(id=CODING_TEMPLATE_ID, name="Coding", agent_ids=[PLAN_PROFILE_ID, BUILD_PROFILE_ID, INTERACTIVE_PROFILE_ID], start_agent_id=PLAN_PROFILE_ID, worktrees_enabled=True),
    ])


class UserSessionTemplatesSettings(SettingsDocument):
    settings_key = "session-templates"
    settings_scope = SettingsScope.USER
    templates: list[SessionTemplate] = Field(default_factory=list)
