from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from mato_loop_backend.providers.base import ToolCall
from mato_loop_backend.tools.registry import EffectiveToolSet


def noninteractive_policy(run: object) -> "NoninteractiveRun | None":
    """Return the execution policy of a run, independent of session retention."""
    policy = getattr(run, "_noninteractive", None)
    return policy if isinstance(policy, NoninteractiveRun) else None


@dataclass(frozen=True, slots=True)
class NoninteractiveRun:
    workflow: str
    allowed_actions: Mapping[str, str]
    on_phase: Callable[[str | None], None]
    timeout: float
    usage_surface: str
    max_tool_calls: int
    max_output_tokens: int
    plain_text: bool = False
    integration_types: frozenset[tuple[str, str]] = frozenset()
    restricted_choices: tuple[tuple[str, str, tuple[str, ...]], ...] = ()
    default_calendar_only: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        object.__setattr__(self, "allowed_actions", MappingProxyType(dict(self.allowed_actions)))

    def restrict(self, tools: EffectiveToolSet) -> EffectiveToolSet:
        return tools.only(*(
            name for name, capability in self.allowed_actions.items()
            if (tool := tools.tools.get(name)) is not None
            and tool.source_type == "integration"
            and tool.definition.instance_argument == "integration_id"
            and tool.definition.authorization_factory is not None
            and [(action.capability, action.category) for action in tool.definition.actions]
            == [(capability, "read")]
            and (name not in self.default_calendar_only or "calendar_key" in tool.default_arguments)
        ))

    def schemas(self, tools: EffectiveToolSet) -> list[dict[str, Any]]:
        schemas = tools.schemas()
        for schema in schemas:
            for name, argument, choices in self.restricted_choices:
                if schema["name"] == name:
                    schema["parameters"]["properties"][argument]["enum"] = list(choices)
        return schemas

    def allows_call(self, call: ToolCall) -> bool:
        return call.name in self.allowed_actions and all(
            tool != call.name or argument not in call.arguments or call.arguments[argument] in choices
            for tool, argument, choices in self.restricted_choices
        )
