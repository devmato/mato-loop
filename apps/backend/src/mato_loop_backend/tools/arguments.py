from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from mato_loop_backend.automations import AutomationError, next_run_at
from mato_loop_backend.models import MemoryCategory
from mato_loop_backend.models.automation import (
    AutomationAction,
    AutomationNotificationMode,
    AutomationOverlap,
)
from mato_loop_backend.personal_variables import (
    PERSONAL_VARIABLE_DESCRIPTION_MAX_LENGTH,
    PERSONAL_VARIABLE_NAME_PATTERN,
)
from mato_loop_backend.settings.models import TrustLevel, normalize_agent_display_name
from mato_loop_backend.tools.argument_errors import invalid_argument

QR_CODE_MAX_CONTENT_BYTES = 2_000

# Result handles are minted with uuid4; ordinary inputs also accept saved and session references.
RUN_RESULT_PATTERN = r"^run-secret:[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
TEMPORARY_REF = r"(?:run|session)-secret:[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
ValueRef = UUID | Annotated[str, Field(pattern=f"^{TEMPORARY_REF}$")]


class ToolArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ResultDataRef(ToolArguments):
    data_ref: UUID = Field(description="Tool result message ID from this run. Copies ordinary text or JSON only.")
    data_path: str = Field(default="", max_length=1_000, description="Optional JSON Pointer.")


class ResultValueRef(ToolArguments):
    value_ref: str = Field(
        pattern=RUN_RESULT_PATTERN,
        description="Current-run result reference. Forwarding to another connection requires permission.",
    )


class ProtectedTextRef(ToolArguments):
    value_ref: ValueRef


class ProtectedText(ToolArguments):
    parts: list[str | ProtectedTextRef] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def needs_a_reference(self) -> ProtectedText:
        if not any(isinstance(part, ProtectedTextRef) for part in self.parts):
            raise invalid_argument("Include at least one protected value reference in parts.", field="parts")
        return self


DELEGATION_TOOLS = frozenset({"task", "task_stop"})


class TaskArguments(ToolArguments):
    description: str | None = Field(default=None, min_length=1, max_length=240, description="Short title for a new subagent only.")
    prompt: str = Field(min_length=1, max_length=8_000)
    session_id: UUID | None = Field(default=None, description="Existing child session to continue or correct.")
    input_files: list[Annotated[str, Field(min_length=1, max_length=1_000)]] = Field(
        default_factory=list, max_length=16,
        description="When starting a child run: absolute paths to individual files in the parent computer temp directory. Read-only for this run.",
    )

    @field_validator("description", "prompt")
    @classmethod
    def normalize_text(cls, value: str | None) -> str | None:
        if value is not None and not (value := value.strip()):
            raise invalid_argument("Use non-blank text.")
        return value

    @model_validator(mode="after")
    def select_child(self) -> TaskArguments:
        if (self.description is None) == (self.session_id is None):
            raise invalid_argument("Use description to start or session_id to continue, not both.", field="description")
        return self


class TaskStopArguments(ToolArguments):
    session_id: UUID


class NotifyArguments(ToolArguments):
    title: str = Field(min_length=1, max_length=240)
    body: str = Field(min_length=1, max_length=500)
    priority: Literal["normal", "warning", "urgent"] = "normal"

    @field_validator("title", "body")
    @classmethod
    def normalize_text(cls, value: str) -> str:
        if not (value := " ".join(value.split())):
            raise invalid_argument("Use non-blank notification text.")
        return value


class TodoItem(ToolArguments):
    content: str = Field(min_length=1, max_length=160)
    status: Literal["pending", "in_progress", "completed", "cancelled"]

    @field_validator("content")
    @classmethod
    def content_must_not_be_blank(cls, value: str) -> str:
        if not (cleaned := value.strip()):
            raise invalid_argument("Use non-blank todo content.")
        return cleaned


class TodoWriteArguments(ToolArguments):
    todos: list[TodoItem] = Field(max_length=12)

    @model_validator(mode="after")
    def only_one_item_may_be_in_progress(self) -> TodoWriteArguments:
        if sum(item.status == "in_progress" for item in self.todos) > 1:
            raise invalid_argument("Mark at most one todo as in_progress.", field="todos")
        return self


class QuestionOption(ToolArguments):
    label: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=500)

    @field_validator("label")
    @classmethod
    def label_must_not_be_blank(cls, value: str) -> str:
        if not (cleaned := value.strip()):
            raise invalid_argument("Use a non-blank label.")
        return cleaned


class QuestionBase(ToolArguments):
    id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,79}$")
    header: str = Field(min_length=1, max_length=30)
    question: str = Field(min_length=1, max_length=2_000)
    default_answers: list[str] = Field(
        default_factory=list,
        max_length=13,
        description="Fallback answers if unanswered.",
    )

    @field_validator("header", "question")
    @classmethod
    def text_must_not_be_blank(cls, value: str) -> str:
        if not (cleaned := value.strip()):
            raise invalid_argument("Use non-blank question text.")
        return cleaned


class QuestionItem(QuestionBase):
    type: Literal["free_text", "single_choice", "multiple_choice"] = Field(
        description=(
            "free_text: text; single_choice: exactly one option; "
            "multiple_choice: one or more options."
        )
    )
    options: list[QuestionOption] = Field(
        default_factory=list,
        max_length=12,
        description="Empty for free_text; 2-12 items for choices.",
    )
    allow_custom: bool = Field(
        default=True,
        description="Allow custom text; do not add an Other option.",
    )
    placeholder: str | None = Field(
        default=None,
        max_length=200,
        description=(
            "free_text only. Omit or use null for choices, even with allow_custom=true."
        ),
    )

    @model_validator(mode="after")
    def shape_matches_type(self) -> QuestionItem:
        if self.type == "free_text":
            if self.options:
                raise invalid_argument("Omit options for free_text questions.", field="options")
            self.allow_custom = False
            return self
        if len(self.options) < 2:
            raise invalid_argument("Provide at least two options for choice questions.", field="options", reason="too_short")
        if self.placeholder is not None:
            raise PydanticCustomError(
                "question_placeholder_not_allowed",
                "choice question must not have a placeholder",
            )
        labels = [option.label for option in self.options]
        if len(labels) != len(set(labels)):
            raise invalid_argument("Use unique option labels.", field="options")
        return self


class QuestionArguments(ToolArguments):
    questions: list[QuestionItem] = Field(
        min_length=1, max_length=5,
    )

    @classmethod
    def model_json_schema(cls, **kwargs: Any) -> dict[str, Any]:
        """Expose type-specific inputs while retaining stored-question compatibility."""
        schema = super().model_json_schema(**kwargs)
        definitions = schema["$defs"]
        question = definitions.pop("QuestionItem")
        properties = question["properties"]
        definitions["FreeTextQuestion"] = {
            **question,
            "properties": {
                **{key: value for key, value in properties.items() if key not in {"options", "allow_custom"}},
                "type": {"const": "free_text", "type": "string"},
                "placeholder": properties["placeholder"] | {"description": "Free-text input hint; omit for choice questions."},
            },
        }
        definitions["ChoiceQuestion"] = {
            **question,
            "properties": {
                **{key: value for key, value in properties.items() if key != "placeholder"},
                "type": properties["type"] | {
                    "enum": ["single_choice", "multiple_choice"],
                    "description": "Select one or multiple options, respectively.",
                },
                "options": properties["options"] | {"minItems": 2},
            },
            "required": [*question["required"], "options"],
        }
        definitions["ChoiceQuestion"]["properties"]["options"].pop("description", None)
        schema["properties"]["questions"]["items"] = {
            "anyOf": [{"$ref": f"#/$defs/{name}"} for name in ("FreeTextQuestion", "ChoiceQuestion")],
        }
        return schema

    @model_validator(mode="after")
    def ids_and_defaults_are_valid(self) -> QuestionArguments:
        ids = [question.id for question in self.questions]
        if len(ids) != len(set(ids)):
            raise invalid_argument("Use unique question IDs.", field="questions")
        for question in self.questions:
            try:
                _validate_question_answer(question, question.default_answers)
            except ValueError as exc:
                raise invalid_argument("Defaults must match the question type and allowed options.", field="questions") from exc
        return self


class PersonalVariableSaveSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(pattern=PERSONAL_VARIABLE_NAME_PATTERN.pattern)
    description: str | None = Field(default=None, max_length=PERSONAL_VARIABLE_DESCRIPTION_MAX_LENGTH)
    secret: bool


class PersonalVariableSaveProposal(ToolArguments):
    name: str = Field(pattern=PERSONAL_VARIABLE_NAME_PATTERN.pattern)
    description: str | None = Field(default=None, max_length=PERSONAL_VARIABLE_DESCRIPTION_MAX_LENGTH)
    secret: bool
    action: Literal["create", "update"]
    variable_id: UUID | None = None
    agent_profile_id: UUID | None = None
    trust_level: TrustLevel

    @model_validator(mode="after")
    def target_matches_action(self) -> PersonalVariableSaveProposal:
        if (self.action == "update") != (self.variable_id is not None):
            raise invalid_argument("Provide variable_id only for update; omit it for create.", field="variable_id")
        return self


class AdministratorQuestionTarget(ToolArguments):
    agent_id: UUID
    alias: str


class ProtectedQuestionItem(QuestionBase):
    type: Literal["value", "password"]
    save_proposal: PersonalVariableSaveProposal | None = None
    one_time: bool = False
    allow_personal_variable_save: bool = False
    administrator: AdministratorQuestionTarget | None = None

    @model_validator(mode="after")
    def type_matches_proposal(self) -> ProtectedQuestionItem:
        if self.default_answers:
            raise invalid_argument("Omit defaults for protected questions.", field="default_answers")
        if self.administrator is not None and (not self.one_time or self.type != "password"):
            raise invalid_argument("Administrator input requires one_time=true and type=password.", field="administrator")
        if self.allow_personal_variable_save and (not self.one_time or self.administrator is not None):
            raise invalid_argument("Only non-administrator one-time input supports optional storage.", field="allow_personal_variable_save")
        if (self.save_proposal is None) == (not self.one_time):
            raise invalid_argument("Provide either save_proposal or one_time=true, not both.", field="save_proposal")
        if self.save_proposal is not None and (
            (self.type == "password") != self.save_proposal.secret
        ):
            raise invalid_argument("Use type=password for secret values and type=value otherwise.", field="type")
        return self


class ProtectedQuestionArguments(ToolArguments):
    questions: list[ProtectedQuestionItem] = Field(min_length=1, max_length=5)

    @model_validator(mode="after")
    def purposes_and_ids_are_valid(self) -> ProtectedQuestionArguments:
        ids = [question.id for question in self.questions]
        if len(ids) != len(set(ids)):
            raise invalid_argument("Use unique question IDs.", field="questions")
        if any(question.one_time for question in self.questions) and not all(
            question.one_time for question in self.questions
        ):
            raise invalid_argument("Do not mix saved and one-time protected questions.", field="questions")
        if not self.questions[0].one_time and len(self.questions) != 1:
            raise invalid_argument("Ask exactly one saved protected question at a time.", field="questions")
        return self


QuestionRequestArguments = QuestionArguments | ProtectedQuestionArguments


@dataclass(frozen=True, slots=True)
class ProtectedQuestionResolution:
    answers: dict[str, list[str]]
    remember_for_session: frozenset[str] = frozenset()


def validate_protected_question_answers(
    questions: ProtectedQuestionArguments, answers: dict[str, list[str]]
) -> dict[str, list[str]]:
    if set(answers) != {question.id for question in questions.questions}:
        raise ValueError("protected question requires one answer per item")
    validated = {}
    for question in questions.questions:
        answer = answers.get(question.id)
        if not isinstance(answer, list) or len(answer) > 1:
            raise ValueError("protected question allows at most one answer per item")
        if not answer:
            validated[question.id] = []
            continue
        value = answer[0]
        if (
            not isinstance(value, str)
            or not value
            or "\0" in value
            or len(value) > 20_000
        ):
            raise ValueError("protected answer is invalid")
        if question.administrator is not None and (len(value) > 4096 or any(char in value for char in "\r\n")):
            raise ValueError("administrator password must be a single line of at most 4096 characters")
        validated[question.id] = [value]
    return validated


def _validate_question_answer(question: QuestionItem, answer: list[str]) -> list[str]:
    if not isinstance(answer, list) or len(answer) != len(set(answer)):
        raise ValueError("answer must be a list of unique strings")
    cleaned = []
    for item in answer:
        if not isinstance(item, str) or len(item) > 20_000:
            raise ValueError("answer item is invalid")
        value = item.strip()
        if value:
            cleaned.append(value)
    if len(cleaned) != len(set(cleaned)):
        raise ValueError("answer items must be unique")
    if question.type == "free_text":
        if len(cleaned) > 1:
            raise ValueError("free-text answer is invalid")
    elif question.type == "single_choice":
        options = {option.label for option in question.options}
        if len(cleaned) > 1 or (
            cleaned and cleaned[0] not in options and not question.allow_custom
        ):
            raise ValueError("single-choice answer is invalid")
    else:
        options = {option.label for option in question.options}
        custom = [item for item in cleaned if item not in options]
        if custom and (not question.allow_custom or len(custom) > 1):
            raise ValueError("multiple-choice answer is invalid")
    return cleaned


def validate_question_answers(
    questions: QuestionArguments, answers: dict[str, list[str]]
) -> dict[str, list[str]]:
    if set(answers) != {question.id for question in questions.questions}:
        raise ValueError("every question requires exactly one answer")
    validated: dict[str, list[str]] = {}
    for question in questions.questions:
        answer = _validate_question_answer(question, answers[question.id])
        validated[question.id] = answer or _validate_question_answer(
            question, question.default_answers
        )
    return validated


class SessionFileReadArguments(ToolArguments):
    root: Literal["session", "workspace"]
    session_id: UUID | None = None

    @model_validator(mode="after")
    def session_target_requires_session_root(self) -> SessionFileReadArguments:
        if self.session_id is not None and self.root != "session":
            raise invalid_argument("Use the session files root when providing session_id.", field="session_id")
        return self


class ElevatedArguments(ToolArguments):
    elevated: bool = False
    sudo_password_ref: ValueRef | None = None

    @model_validator(mode="after")
    def valid_elevation(self):
        if self.sudo_password_ref is not None and not self.elevated:
            raise invalid_argument("Set elevated=true when providing sudo_password_ref.", field="sudo_password_ref")
        if self.elevated and getattr(self, "root", "workspace") != "workspace":
            raise invalid_argument("Elevated access requires the computer root.", field="root")
        return self


class ReadArguments(SessionFileReadArguments, ElevatedArguments):
    path: str = Field(min_length=1, max_length=1_000)
    offset: int = Field(default=1, ge=1)
    limit: int = Field(default=1_000, ge=1, le=1_000)
    pdf_pages: list[Annotated[int, Field(ge=1, strict=True)]] = Field(
        default_factory=list, max_length=8,
        description="1-based visual PDF pages.",
    )

    @model_validator(mode="after")
    def pdf_requires_regular_read(self) -> ReadArguments:
        if self.pdf_pages and (self.elevated or not self.path.lower().endswith(".pdf")):
            raise invalid_argument("Use pdf_pages only for non-elevated reads of PDF files.", field="pdf_pages")
        self.pdf_pages = sorted(set(self.pdf_pages))
        return self


class GlobArguments(SessionFileReadArguments):
    pattern: str = Field(min_length=1, max_length=1_000, pattern=r"^[^\x00]+$")
    path: str = Field(default=".", max_length=1_000)


class GrepArguments(GlobArguments):
    pattern: str = Field(min_length=1, max_length=4_096, pattern=r"^[^\x00]+$")
    include: str | None = Field(
        default=None, min_length=1, max_length=1_000, pattern=r"^[^\x00]+$"
    )
    literal: bool = Field(default=False, strict=True)
    case_sensitive: bool = Field(default=True, alias="caseSensitive", strict=True)
    limit: int = Field(default=100, ge=1, le=100, strict=True)
    output_mode: Literal["content", "files_with_matches", "count"] = "files_with_matches"
    context: int = Field(default=0, ge=0, le=10, strict=True)

    @model_validator(mode="after")
    def context_requires_content(self) -> GrepArguments:
        if self.context:
            if "output_mode" not in self.model_fields_set:
                self.output_mode = "content"
            elif self.output_mode != "content":
                raise invalid_argument("Use context only with output_mode=content.", field="context")
        return self


class ProvideFileArguments(SessionFileReadArguments):
    path: str | None = Field(default=None, min_length=1, max_length=1_000)
    paths: list[Annotated[str, Field(min_length=1, max_length=1_000)]] | None = Field(
        default=None, min_length=1, max_length=1_000
    )

    @model_validator(mode="after")
    def select_source(self) -> ProvideFileArguments:
        if (self.path is None) == (self.paths is None):
            raise invalid_argument("Provide exactly one of path or paths.", field="path")
        return self


class RenderHtmlArguments(ToolArguments):
    title: str = Field(min_length=1, max_length=100, pattern=r"[^\s]", description="Short title. Reuse it to revise the same view.")
    html: str = Field(min_length=1, max_length=128_000, pattern=r"[^\s]", description="Self-contained HTML with inline CSS and scripts.")


def _legacy_protected_file_text(value: Any, fields: tuple[str, ...]) -> Any:
    """Read persisted protected calls without rewriting their approval-bound arguments."""
    if not isinstance(value, dict):
        return value
    result = dict(value)
    for field in fields:
        protected = f"protected_{field}"
        if isinstance(result.get(field), dict) and "parts" in result[field] and protected not in result:
            result[protected] = result.pop(field)
    return result


def _require_file_text(text: str | None, protected: ProtectedText | None, field: str) -> None:
    if text is not None and "\0" in text:
        raise invalid_argument("Use text without NUL characters.", field=field)
    if (text is None) == (protected is None):
        raise invalid_argument(
            f"Set exactly one of {field} (text string) and protected_{field} (protected text object). Omit the other.",
            field=field,
        )


class WriteFileArguments(ElevatedArguments):
    root: Literal["session", "workspace"] = "workspace"
    path: str = Field(min_length=1, max_length=1_000)
    content: str | None = Field(
        default=None, max_length=1_000_000,
        description="Text or serialized JSON.",
    )
    protected_content: ProtectedText | None = None
    data_ref: UUID | None = Field(
        default=None, description="Current-run toolResultReference.arguments.message_id (non-secret).",
    )
    data_path: str = Field(
        default="", max_length=1_000,
        description="JSON Pointer into data_ref; omit for full result.",
    )

    @model_validator(mode="before")
    @classmethod
    def legacy_protected_text(cls, value: Any) -> Any:
        return _legacy_protected_file_text(value, ("content",))

    @model_validator(mode="after")
    def require_content(self) -> WriteFileArguments:
        if sum(value is not None for value in (self.content, self.protected_content, self.data_ref)) != 1:
            raise invalid_argument("Set exactly one of content, protected_content or data_ref.", field="content")
        if self.data_ref is None:
            if self.data_path:
                raise invalid_argument("Use data_path only with data_ref.", field="data_path")
            _require_file_text(self.content, self.protected_content, "content")
        return self


class EditFileArguments(ElevatedArguments):
    root: Literal["session", "workspace"] = "workspace"
    path: str = Field(min_length=1, max_length=1_000)
    old_text: str | None = Field(
        default=None, alias="oldString", min_length=1, max_length=1_000_000,
    )
    new_text: str | None = Field(
        default=None, alias="newString", max_length=1_000_000,
    )
    protected_old_text: ProtectedText | None = Field(
        default=None, alias="protected_oldString",
    )
    protected_new_text: ProtectedText | None = Field(
        default=None, alias="protected_newString",
    )
    replace_all: bool = Field(default=False, alias="replaceAll")

    @model_validator(mode="before")
    @classmethod
    def legacy_protected_text(cls, value: Any) -> Any:
        return _legacy_protected_file_text(value, ("oldString", "newString"))

    @model_validator(mode="after")
    def require_change(self) -> EditFileArguments:
        _require_file_text(self.old_text, self.protected_old_text, "oldString")
        _require_file_text(self.new_text, self.protected_new_text, "newString")
        if (self.old_text, self.protected_old_text) == (self.new_text, self.protected_new_text):
            raise invalid_argument("newString must differ from oldString.", field="newString")
        return self


class CreateDirectoryArguments(ToolArguments):
    root: Literal["session", "workspace"]
    path: str = Field(min_length=1, max_length=1_000)


class ApplyPatchArguments(ToolArguments):
    patch: str = Field(alias="patchText", min_length=1, max_length=512 * 1024)

    @field_validator("patch")
    @classmethod
    def validate_patch_envelope(cls, value: str) -> str:
        if value.startswith("[Persisted patch text omitted: "):
            raise invalid_argument(
                "Read the affected files and construct a new patch. Omitted historical patch "
                "content cannot be reused.",
                field="patchText",
                reason="omitted_content",
            )
        if (
            "\r" in value
            or "\0" in value
            or not value.startswith("*** Begin Patch\n")
            or value.rstrip("\n").split("\n")[-1] != "*** End Patch"
        ):
            raise invalid_argument("Use LF text with *** Begin Patch and *** End Patch on separate boundary lines.", reason="invalid_format")
        return value


class DeletePathArguments(ElevatedArguments):
    root: Literal["session", "workspace"]
    path: str = Field(min_length=1, max_length=1_000)
    recursive: bool = False


class CopyPathArguments(ToolArguments):
    source_root: Literal["session", "workspace"]
    source_path: str = Field(min_length=1, max_length=1_000)
    destination_root: Literal["session", "workspace"]
    destination_path: str = Field(min_length=1, max_length=1_000)


class MovePathArguments(CopyPathArguments):
    pass


class ShellJobArguments(ToolArguments):
    action: Literal["list", "status", "stop"] = Field(
        description="Use stop to cancel the specified job, status to inspect it, and list to discover jobs."
    )
    job_id: UUID | None = Field(default=None, description="Job ID from shell_run or list. Omit for list.")

    @model_validator(mode="after")
    def require_job_id_for_single_job(self) -> ShellJobArguments:
        if (self.job_id is None) != (self.action == "list"):
            raise invalid_argument("Omit job_id for list; provide it for status or stop.", field="job_id")
        return self


class ShellRunArguments(ElevatedArguments):
    command: str = Field(
        min_length=1,
        max_length=256 * 1024,
        description=(
            "Write readable source code for the selected shell. Insert a newline between separate commands, "
            'for example "uname -r\\ndf -h" instead of "uname -r; df -h". '
            "Indent blocks and wrap long lines without changing exit behavior."
        ),
    )
    background: bool = Field(
        default=False, strict=True,
        description="Start an ordinary shell command in the background in an interactive chat.",
    )
    environment: dict[
        Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")],
        ValueRef,
    ] = Field(default_factory=dict, max_length=32)
    timeout: float | None = Field(
        default=None, strict=True, gt=0, le=3600,
        description="Hard time limit in seconds, even in the background. The computer's configured cap still applies.",
    )

    @field_validator("environment")
    @classmethod
    def environment_must_not_replace_host_identity(
        cls, value: dict[str, UUID | str]
    ) -> dict[str, UUID | str]:
        protected = {
            "BASHOPTS",
            "BASH_ENV",
            "CDPATH",
            "CLASSPATH",
            "ENV",
            "GLOBIGNORE",
            "HOME",
            "IFS",
            "JAVA_TOOL_OPTIONS",
            "LANG",
            "LD_LIBRARY_PATH",
            "LD_PRELOAD",
            "LOGNAME",
            "NODE_OPTIONS",
            "NODE_PATH",
            "PATH",
            "PERL5LIB",
            "PERL5OPT",
            "PS4",
            "PWD",
            "PYTHONHOME",
            "PYTHONPATH",
            "RUBYLIB",
            "RUBYOPT",
            "SHELL",
            "SHELLOPTS",
            "USER",
            "ZDOTDIR",
            "_JAVA_OPTIONS",
        }
        if protected.intersection(value) or any(
            name.startswith(("DYLD_", "GIT_CONFIG_")) for name in value
        ):
            raise invalid_argument("Do not replace host identity or process startup environment variables.")
        return value

class VariableReadArguments(ToolArguments):
    name: str | None = Field(
        default=None, pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,119}$"
    )
    prefix: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,119}$",
        description="Secret base name, e.g. API_TOKEN. Matches API_TOKEN and API_TOKEN_* case-insensitively. Omit name.",
    )
    query: str | None = Field(
        default=None, min_length=1, max_length=500,
        description="Search names and descriptions for this literal text, ignoring case. Use a known host or purpose, never a secret value. Omit name and prefix.",
    )

    @model_validator(mode="after")
    def validate_lookup(self) -> VariableReadArguments:
        if self.query is not None:
            if self.name is not None or self.prefix is not None:
                raise invalid_argument("Use query without name or prefix.", field="query")
            self.query = self.query.strip()
            if not self.query:
                raise invalid_argument("Enter non-blank search text.", field="query")
        if self.name is not None and self.prefix is not None:
            raise invalid_argument("Use either name or prefix, not both.", field="prefix")
        return self


class VariableWriteArguments(ToolArguments):
    name: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,119}$")
    description: str | None = Field(
        default=None,
        max_length=500,
        description="Optional purpose; never include the value.",
    )
    secret: bool
    variable_id: UUID | None = None


class SecretInputField(ToolArguments):
    name: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
    label: str = Field(min_length=1, max_length=30)
    question: str = Field(min_length=1, max_length=2_000)
    description: str | None = Field(
        default=None,
        max_length=500,
        description="Optional purpose for session reuse; never include the value.",
    )
    masked: bool = True
    refresh: bool = Field(
        default=False,
        description="Request a new value for this name instead of reusing a stored value. Use after rejected authentication.",
    )
    administrator: bool = Field(
        default=False,
        description="Authenticate to the selected computer with this password input; actions require separate authorization.",
    )

    @field_validator("label", "question")
    @classmethod
    def text_must_not_be_blank(cls, value: str) -> str:
        if not (cleaned := value.strip()):
            raise invalid_argument("Use non-blank input text.")
        return cleaned


class SecretInputArguments(ToolArguments):
    inputs: list[SecretInputField] = Field(min_length=1, max_length=5)

    @model_validator(mode="after")
    def names_are_unique(self) -> SecretInputArguments:
        names = [item.name for item in self.inputs]
        if len(names) != len(set(names)):
            raise invalid_argument("Use unique input names.", field="inputs")
        if sum(item.administrator for item in self.inputs) > 1 or any(
            item.administrator and not item.masked for item in self.inputs
        ):
            raise invalid_argument("Use at most one administrator input and keep it masked.", field="inputs")
        return self


class SystemInfoArguments(ToolArguments):
    pass


class ChangeDirectoryArguments(ToolArguments):
    root: Literal["session", "workspace"] = "workspace"
    path: str = Field(min_length=1, max_length=4096)


class ListExecutionAgentsArguments(ToolArguments):
    pass


class SelectExecutionAgentArguments(ToolArguments):
    agent_id: UUID


class WebSearchArguments(ToolArguments):
    query: str = Field(
        min_length=1,
        max_length=2_000,
        description=(
            "One compact search-engine query for one information need. Preserve user-supplied dates, "
            "versions, model numbers, and exact names; never add a date."
        ),
    )
    search_type: Literal["web", "images"] = "web"
    timeout: int | None = Field(
        default=None, ge=1, le=35,
        description="Optional search deadline in seconds. Omit for the provider default.",
    )


class WebFetchArguments(ToolArguments):
    url: str = Field(min_length=1, max_length=1_200)
    format: Literal["markdown", "text", "html"] = "markdown"
    timeout: int | None = Field(
        default=None, ge=1, le=120,
        description="Total timeout in seconds. Omit for the configured provider default.",
    )
    pdf_pages: list[Annotated[int, Field(ge=1)]] = Field(
        default_factory=list,
        max_length=8,
        description=(
            "PDF pages to attach as images for layout; omit for text."
        ),
    )

    @field_validator("pdf_pages")
    @classmethod
    def normalize_pdf_pages(cls, value: list[int]) -> list[int]:
        return sorted(set(value))


class WebIqSearchArguments(WebSearchArguments):
    query: str = Field(
        min_length=1, max_length=1_000,
        description=WebSearchArguments.model_fields["query"].description,
    )


class WebIqWebFetchArguments(WebFetchArguments):
    format: Literal["text"] = "text"
    query: str | None = Field(
        default=None, min_length=1, max_length=1_000,
        description="Required relevance query for the passages to extract. Omit only with pdf_pages.",
    )

    @model_validator(mode="after")
    def require_passage_query(self) -> WebIqWebFetchArguments:
        if not self.pdf_pages and (self.query is None or not self.query.strip()):
            raise invalid_argument("Provide a relevance query for Web IQ passages.", field="query")
        return self


class JinaWebFetchArguments(WebFetchArguments):
    engine: Literal["auto", "browser", "curl"] = Field(
        default="auto", description="Jina Reader engine, not the computer's Browser integration. browser renders JavaScript but cannot click, type, submit forms or automate consent/login. Use computer tools for page interaction. Matching Jina cookies disallow engine=curl; auto handles engine selection.",
    )
    remove_overlay: bool | None = Field(default=None, description="Remove overlays; omit for the connection default.")
    no_cache: bool = Field(default=False, description="Bypass Reader's existing cache for fresh content.")
    target_selector: str | None = Field(default=None, min_length=1, max_length=1000, pattern=r"^[^\x00-\x1f\x7f]+$", description="CSS selector for the content to extract; also waits for it.")
    wait_for_selector: str | None = Field(default=None, min_length=1, max_length=1000, pattern=r"^[^\x00-\x1f\x7f]+$", description="CSS selector to wait for before extraction.")
    remove_selector: str | None = Field(default=None, min_length=1, max_length=1000, pattern=r"^[^\x00-\x1f\x7f]+$", description="CSS selector for elements to exclude.")
    with_links_summary: bool = Field(default=False, description="Include the page's link overview.")
    with_images_summary: bool = Field(default=False, description="Include image URLs, not image attachments or generated descriptions.")

    @model_validator(mode="after")
    def pdf_pages_use_direct_fetch(self) -> JinaWebFetchArguments:
        if self.pdf_pages and self.model_fields_set - WebFetchArguments.model_fields.keys():
            raise invalid_argument("Omit Reader-specific options when requesting direct PDF page rendering.", field="pdf_pages")
        return self


class DownloadFileArguments(ToolArguments):
    url: str | None = Field(default=None, min_length=1, max_length=1_200)
    url_ref: str | None = Field(
        default=None, pattern=RUN_RESULT_PATTERN,
        description="Protected HTTPS result URL from this run.",
    )
    path: str | None = Field(default=None, min_length=1, max_length=1_000)

    @model_validator(mode="after")
    def download_source(self) -> DownloadFileArguments:
        if (self.url is None) == (self.url_ref is None):
            raise invalid_argument("Set exactly one of url or url_ref.", field="url")
        if self.url_ref and not self.path:
            raise invalid_argument("Set path for a protected download.", field="path", reason="missing")
        return self


class FetchTranscriptArguments(ToolArguments):
    url: str = Field(
        min_length=1,
        max_length=1_200,
        description=(
            "Complete remote media page URL. Pass a URL, not a video ID, caption endpoint, "
            "attachment ID, or file path."
        ),
    )
    language: str | None = Field(
        default=None,
        min_length=2,
        max_length=35,
        pattern=r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$",
        description=(
            "Preferred existing caption language as a BCP 47 tag, for example de or en-US. "
            "Omit unless the user requests a language. If unavailable, the host selects the "
            "original language; this never translates or transcribes media."
        ),
    )


class GenerateImageArguments(ToolArguments):
    prompt: str = Field(min_length=1, max_length=20_000)
    width: int | None = Field(default=None, ge=64, le=4_096)
    height: int | None = Field(default=None, ge=64, le=4_096)
    seed: int | None = Field(default=None, ge=0)


class WifiQrArguments(ToolArguments):
    ssid: str | ProtectedText
    password: str | ProtectedText | None = None
    security: str | ProtectedText = "WPA"
    hidden: bool = False


class GenerateQrCodeArguments(ToolArguments):
    content: Annotated[str, Field(min_length=1, max_length=2_000)] | ProtectedText | None = None
    wifi: WifiQrArguments | None = None

    @model_validator(mode="after")
    def choose_payload(self) -> GenerateQrCodeArguments:
        if (self.content is None) == (self.wifi is None):
            raise invalid_argument("Provide exactly one of content or wifi.", field="content")
        return self

    @field_validator("content")
    @classmethod
    def content_fits_qr_code(cls, value: str | ProtectedText | None) -> str | ProtectedText | None:
        if isinstance(value, str) and len(value.encode("utf-8")) > QR_CODE_MAX_CONTENT_BYTES:
            raise invalid_argument("Use at most 2000 UTF-8 bytes for QR content.", reason="too_long")
        return value


class FileReference(ToolArguments):
    root: Literal["session", "workspace"]
    path: str = Field(min_length=1, max_length=2_000)


class ReadQrCodeArguments(FileReference):
    pass


class EditImageArguments(ToolArguments):
    prompt: str = Field(
        min_length=1,
        max_length=20_000,
        description=(
            "Standalone edit contract. Put the base edit target first as Image 1, identify every "
            "other input only by its reference role, and state the requested delta before the "
            "invariants. For localized edits, keep Image 1 as the same scene and preserve its canvas, "
            "crop, framing, camera, perspective, geometry, identity, and unrelated content. Quote "
            "visible text that must remain verbatim."
        ),
    )
    images: list[FileReference] = Field(
        min_length=1,
        max_length=5,
        description=(
            "One to five image files, ordered as Image 1, "
            "Image 2, and so on."
        ),
    )

    @field_validator("images")
    @classmethod
    def unique_images(cls, value: list[FileReference]) -> list[FileReference]:
        if len({(item.root, item.path) for item in value}) != len(value):
            raise invalid_argument("Reference each image only once.")
        return value


class GenerateVideoArguments(ToolArguments):
    prompt: str = Field(min_length=1, max_length=50_000, pattern=r"\S")
    duration: int = Field(default=5, ge=4, le=15, strict=True, description="Duration in seconds.")
    resolution: Literal["480P", "768P", "1080P", "2K"] = "768P"
    aspect_ratio: Literal["21:9", "16:9", "4:3", "1:1", "3:4", "9:16"] = "16:9"
    generate_audio: bool = Field(default=False, strict=True)
    first_frame: FileReference | None = None
    last_frame: FileReference | None = None
    resume_ref: str | None = Field(
        default=None, min_length=1, max_length=512, pattern=r"^[A-Za-z0-9_-]+={0,2}$",
        description="Copy from a pending result in this session. Keep all other arguments unchanged.",
    )


class GenerateSpeechArguments(ToolArguments):
    text: str = Field(min_length=1, max_length=100_000)
    voice: str | None = Field(default=None, min_length=1, max_length=500)
    speed: float = Field(default=1.0, ge=0.25, le=4.0)


class GenerateAudioArguments(ToolArguments):
    prompt: str = Field(min_length=1, max_length=20_000)
    duration_seconds: float | None = Field(default=None, gt=0, le=3_600)
    lyrics: str | None = Field(default=None, max_length=100_000)
    vocal_language: str | None = Field(default=None, min_length=2, max_length=35)
    seed: int | None = Field(default=None, ge=0)


class SessionReadArguments(ToolArguments):
    session_id: UUID | None = Field(
        default=None,
        description="Session UUID; omit only for the current session.",
    )
    after_message_id: UUID | None = Field(
        default=None,
        description="Latest nextAfterMessageId for this session, not a message ID.",
    )
    around_message_id: UUID | None = Field(
        default=None,
        description="ID from session discovery or compacted history; never invent it.",
    )
    limit: int = Field(default=30, ge=1, le=50)

    @model_validator(mode="after")
    def one_position(self) -> SessionReadArguments:
        if self.after_message_id is not None and self.around_message_id is not None:
            raise invalid_argument("Provide at most one of after_message_id and around_message_id.", field="around_message_id")
        return self


class SessionToolResultReadArguments(ToolArguments):
    message_id: UUID = Field(description="Current-session tool message UUID from toolResultReference.arguments.message_id or session_read, not a toolCallId or resource ID.")
    offset: int = Field(default=0, ge=0)


class SessionSearchArguments(ToolArguments):
    query: str = Field(min_length=1, max_length=500)
    include_private: bool = False
    limit: int = Field(default=10, ge=1, le=20)


class ContextSearchArguments(ToolArguments):
    query: str = Field(min_length=1, max_length=2_000)
    include_private: bool = False
    scope: Literal["all", "memories", "sessions"] = "all"
    session_id: UUID | None = Field(
        default=None, description="Restrict search to this known conversation; searches sessions only.",
    )
    all_projects: bool = Field(
        default=False,
        description="Search other projects for a concrete need.",
    )
    limit: int = Field(default=3, ge=1, le=10, description="Maximum results per source.")

    @model_validator(mode="after")
    def validate_scope(self) -> ContextSearchArguments:
        if self.session_id is not None and self.scope == "memories":
            raise invalid_argument("Use session_id only with scope=all or scope=sessions.", field="session_id")
        if not self.query.strip():
            raise invalid_argument("Use a non-blank query.", field="query")
        return self


class MemoryBrowseArguments(ToolArguments):
    category: MemoryCategory | None = None
    cursor_updated_at: datetime | None = None
    cursor_id: UUID | None = None
    limit: int = Field(default=10, ge=1, le=50)

    @model_validator(mode="after")
    def validate_cursor(self) -> MemoryBrowseArguments:
        if (self.cursor_updated_at is None) != (self.cursor_id is None):
            raise invalid_argument("Provide cursor_updated_at and cursor_id together.", field="cursor_id")
        return self


class SessionBrowseArguments(ToolArguments):
    view: Literal["recent", "work"] = "recent"
    include_private: bool = False
    limit: int = Field(default=10, ge=1, le=20)


class MemoryWriteArguments(ToolArguments):
    action: Literal["create", "update", "forget"]
    memory_id: UUID | None = None
    expected_revision: int | None = Field(default=None, ge=1)
    content: str | None = Field(default=None, min_length=1, max_length=20_000)
    category: MemoryCategory | None = Field(
        default=None,
        description=(
            "Names and personal identity use identity; occupations use fact."
        )
    )
    pin: bool = Field(
        default=False,
        description=(
            "Set true when the latest user explicitly asks to always consider this memory "
            "in future answers, including answers about a stated topic. Plain remember or "
            "store wording stays false. Example: 'Always consider this for meal suggestions' "
            "means true. False does not unpin."
        ),
    )

    @field_validator("content")
    @classmethod
    def content_must_not_be_blank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise invalid_argument("Use non-blank content.")
        return cleaned

    @model_validator(mode="after")
    def memory_id_matches_action(self) -> MemoryWriteArguments:
        if self.action in {"update", "forget"} and self.memory_id is None:
            raise invalid_argument("Provide memory_id for update and forget.", field="memory_id", reason="missing")
        if self.action in {"update", "forget"} and self.expected_revision is None:
            raise invalid_argument("Provide expected_revision for update and forget.", field="expected_revision", reason="missing")
        if self.action == "create":
            self.memory_id = None
            self.expected_revision = None
        if self.action in {"create", "update"} and (
            self.content is None or self.category is None
        ):
            raise invalid_argument("Provide content and category for create and update.", field="content" if self.content is None else "category", reason="missing")
        if self.action == "forget":
            if self.pin:
                raise invalid_argument("Omit pin or set it to false for forget.", field="pin")
            self.content = None
            self.category = None
        return self


class MemoryRetrieveArguments(ToolArguments):
    purpose: Literal["context", "write"] = Field(
        default="context",
        description="Use write when this lookup prepares a memory_write; otherwise context.",
    )
    mode: Literal["search", "browse"] = Field(
        description="Required: pass search with query for a topic, or browse without query for an overview."
    )
    query: str | None = Field(
        default=None,
        min_length=1,
        max_length=2_000,
        description="Required for search and forbidden for browse.",
    )
    category: MemoryCategory | None = Field(
        default=None, description="Optional memory-category filter."
    )
    cursor_updated_at: datetime | None = Field(
        default=None,
        description="Timestamp from nextCursor; pair with cursor_id.",
    )
    cursor_id: UUID | None = Field(
        default=None,
        description="Memory ID from nextCursor; pair with cursor_updated_at.",
    )
    limit: int = Field(default=10, ge=1, le=50, description="Maximum returned items.")

    @model_validator(mode="after")
    def query_matches_mode(self) -> MemoryRetrieveArguments:
        if self.mode == "search" and self.query is None:
            raise invalid_argument("Provide query for mode=search.", field="query", reason="missing")
        if self.mode == "browse" and self.query is not None:
            raise invalid_argument("Omit query for mode=browse.", field="query")
        if (self.cursor_updated_at is None) != (self.cursor_id is None):
            raise invalid_argument("Provide cursor_updated_at and cursor_id together.", field="cursor_id")
        if self.mode == "search" and self.cursor_updated_at is not None:
            raise invalid_argument("Use cursors only for mode=browse.", field="cursor_updated_at")
        return self


class UpdateAgentIdentityArguments(ToolArguments):
    display_name: str | None = Field(default=None, min_length=1, max_length=80)
    set_as_default: bool | None = Field(
        default=None, strict=True,
        description="True makes the active or newly created personal persona the account default. False clears the personal default. Omit to keep it unchanged.",
    )
    instructions: str | None = Field(
        default=None,
        max_length=16_000,
        description=(
            "Copy explicit user-supplied persona instructions exactly. Do not paraphrase, "
            "translate, strengthen, or add qualifiers."
        ),
    )

    @field_validator("display_name")
    @classmethod
    def validate_display_name(cls, value: str | None) -> str | None:
        if value is None:
            raise invalid_argument("Omit display_name to preserve it; do not send null.")
        try:
            return normalize_agent_display_name(value)
        except ValueError as exc:
            raise invalid_argument("Use a non-blank display name of at most 80 characters without control characters.") from exc

    @field_validator("instructions")
    @classmethod
    def normalize_instructions(cls, value: str | None) -> str | None:
        if value is None:
            raise invalid_argument("Omit instructions to preserve them; do not send null.")
        return value.strip()

    @model_validator(mode="after")
    def require_change(self) -> UpdateAgentIdentityArguments:
        if self.display_name is None and self.instructions is None and self.set_as_default is None:
            raise invalid_argument("Provide display_name, instructions or set_as_default.", reason="missing")
        return self


class UpdateUserProfileArguments(ToolArguments):
    model_scope: Literal[
        "current_model", "private_models", "public_models", "both_models"
    ] = Field(
        default="current_model",
        description=(
            "Target current_model unless the user explicitly requests private, public, or both models."
        ),
    )
    full_name: str | None = Field(
        default=None,
        max_length=20_000,
        description="The user's complete name, not the name used to address them.",
    )
    preferred_name: str | None = Field(
        default=None,
        max_length=20_000,
        description="The name to use when addressing the user.",
    )
    form_of_address: str | None = Field(default=None, max_length=20_000)
    pronouns: str | None = Field(default=None, max_length=20_000)
    primary_language: str | None = Field(default=None, max_length=20_000)
    primary_residence: str | None = Field(default=None, max_length=20_000)

    @field_validator(
        "full_name",
        "preferred_name",
        "form_of_address",
        "pronouns",
        "primary_language",
        "primary_residence",
    )
    @classmethod
    def normalize_profile_value(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not (cleaned := value.strip()):
            raise invalid_argument("Use non-blank profile values.")
        return cleaned

    @model_validator(mode="after")
    def require_change(self) -> UpdateUserProfileArguments:
        if not self.model_fields_set.intersection(
            {
                "full_name",
                "preferred_name",
                "form_of_address",
                "pronouns",
                "primary_language",
                "primary_residence",
            }
        ):
            raise invalid_argument("Provide at least one profile field to update.", reason="missing")
        return self


class PersonalSettingsArguments(ToolArguments):
    action: Literal["list", "get", "update", "create", "delete"]
    area: Literal["memory", "user_profile", "agent_identity", "integrations", "variables", "skills"] | None = None
    changes: dict[str, Any] | None = Field(default=None, max_length=20)
    model_scope: Literal[
        "current_model", "private_models", "public_models", "both_models"
    ] = "current_model"
    integration_id: UUID | None = None
    adapter_type: str | None = None
    variable_id: UUID | None = None

    @model_validator(mode="after")
    def validate_operation(self) -> PersonalSettingsArguments:
        if self.action == "list":
            if self.changes is not None:
                raise invalid_argument("Omit changes for list.", field="changes")
            if self.integration_id is not None:
                raise invalid_argument("Omit integration_id for list.", field="integration_id")
        elif self.area is None:
            raise invalid_argument("Provide area for this action.", field="area", reason="missing")
        elif self.action in {"create", "delete"} and self.area not in {"integrations", "variables"}:
            raise invalid_argument("Use create and delete only for integrations or variables.", field="area")
        elif self.action in {"create", "update"} and not self.changes:
            raise invalid_argument("Provide non-empty changes for create and update.", field="changes", reason="missing")
        elif self.action in {"get", "delete"} and self.changes is not None:
            raise invalid_argument("Omit changes for get and delete.", field="changes")
        if self.integration_id is not None and self.area != "integrations":
            raise invalid_argument("Use integration_id only with area=integrations.", field="integration_id")
        if self.area == "integrations" and self.action in {"update", "delete"} and self.integration_id is None and self.adapter_type != "search_selection":
            raise invalid_argument("Provide integration_id for integration updates and deletion.", field="integration_id", reason="missing")
        if self.adapter_type == "search_selection" and self.action not in {"get", "update"}:
            raise invalid_argument("Use get or update for search_selection.", field="action")
        if self.adapter_type == "caldav_defaults" and (self.action not in {"get", "update"} or self.integration_id is None):
            raise invalid_argument("Use get or update with integration_id for caldav_defaults.", field="integration_id")
        if self.action == "create" and (self.integration_id is not None or self.variable_id is not None):
            raise invalid_argument("Omit integration_id and variable_id for create; the server assigns IDs.", field="integration_id" if self.integration_id is not None else "variable_id")
        if self.adapter_type is not None and self.area != "integrations":
            raise invalid_argument("Use adapter_type only with area=integrations.", field="adapter_type")
        if self.area == "integrations" and self.action == "create" and self.adapter_type is None:
            raise invalid_argument("Provide adapter_type when creating an integration.", field="adapter_type", reason="missing")
        if self.variable_id is not None and self.area != "variables":
            raise invalid_argument("Use variable_id only with area=variables.", field="variable_id")
        if self.area == "variables" and self.action in {"update", "delete"} and self.variable_id is None:
            raise invalid_argument("Provide variable_id for variable updates and deletion.", field="variable_id", reason="missing")
        if self.model_scope != "current_model" and self.area != "user_profile":
            raise invalid_argument("Use model_scope only with area=user_profile.", field="model_scope")
        return self


class SaveSkillArguments(ToolArguments):
    scope: Literal["personal", "instance"] = Field(default="personal", description="Global requires explicit request and admin rights.")
    path: str = Field(min_length=1, max_length=500)
    skill_id: UUID | None = Field(default=None, description="Omit to create.")
    expected_revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$", description="Base revision for updates.")
    executable_paths: list[str] = Field(default_factory=list, max_length=256, description="Executable package-relative paths.")

    @model_validator(mode="after")
    def require_update_revision(self) -> SaveSkillArguments:
        if (self.skill_id is None) != (self.expected_revision is None):
            raise invalid_argument("Provide skill_id and expected_revision together for updates; omit both for create.", field="expected_revision")
        return self


class EditSkillArguments(ToolArguments):
    scope: Literal["personal", "instance"] = "personal"
    skill_id: UUID = Field(description="Exact catalog ID.")


class LoadSkillArguments(ToolArguments):
    skill_id: UUID = Field(description="Exact catalog ID.")
    on_computer: bool = Field(default=False, description="Prepare package files only when a local script or tool needs a computer path. Reload after switching computers.")


class ReadSkillFileArguments(ToolArguments):
    skill_id: UUID = Field(description="Exact ID of a skill loaded in this run.")
    path: str = Field(min_length=1, max_length=500, description="Relative text file path listed in the loaded skill's resources.")
    offset: int = Field(default=1, ge=1)
    limit: int = Field(default=200, ge=1, le=1000)


class AutomationScheduleArguments(ToolArguments):
    cron: str | None = Field(
        default=None,
        min_length=1,
        max_length=255,
    )
    timezone: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
    )
    run_at: datetime | None = None
    valid_until: datetime | None = Field(
        default=None,
        description="Cron only; not with run_at.",
    )
    enabled: bool = True

    @field_validator("cron", "timezone")
    @classmethod
    def normalize_schedule_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not (cleaned := value.strip()):
            raise invalid_argument("Use non-blank schedule values.")
        return cleaned

    @model_validator(mode="after")
    def schedule_is_valid(self) -> AutomationScheduleArguments:
        if self.valid_until is not None and (
            self.valid_until.tzinfo is None or self.valid_until.utcoffset() is None
        ):
            raise invalid_argument("Include a timezone offset in valid_until.", field="valid_until")
        if self.run_at is None:
            if self.cron is None or self.timezone is None:
                raise invalid_argument("Provide cron and timezone together.", field="cron" if self.cron is None else "timezone", reason="missing")
            try:
                next_run_at(self.cron, self.timezone, datetime.now(UTC))
            except AutomationError as exc:
                raise invalid_argument("Use a valid five-field cron expression and IANA timezone with a future occurrence.", field=exc.field) from exc
        elif (
            self.cron is not None
            or self.valid_until is not None
            or self.run_at.tzinfo is None
            or self.run_at.utcoffset() is None
        ):
            raise invalid_argument("Include a timezone offset in run_at and omit cron and valid_until.", field="run_at")
        else:
            self.timezone = None
        return self


class AutomationDefinitionArguments(ToolArguments):
    name: str = Field(min_length=1, max_length=240)
    task: str = Field(
        min_length=1, max_length=40_000,
        description=(
            "Instructions for one agent run or literal notification text. Put start times and recurrence only in schedules. "
            "Keep time constraints that affect the work itself, such as checking the last 24 hours."
        ),
    )
    enabled: bool = True
    schedules: list[AutomationScheduleArguments] = Field(
        max_length=50,
        description="When to start runs. Empty when no time-based starts are needed.",
    )
    run_action: AutomationAction = Field(
        default="agent",
        description=(
            "One action for all triggers. notify sends name and up to 4000 characters of task without AI. "
            "A webhook may supply the message text."
        ),
    )
    overlap: AutomationOverlap = Field(
        default="skip",
        description=(
            "When busy, skip or queue automatic agent runs (including webhooks). merge combines queued events "
            "with the same trigger and revision in bounded batches. Manual agent starts fail when busy."
        ),
    )
    notification_mode: AutomationNotificationMode = Field(
        default="agent",
        description=(
            "Successful agent runs only: always notifies even after silence; agent lets the agent decide; "
            "errors_only suppresses even explicit notices. Errors and requests are unaffected."
        ),
    )

    @field_validator("name", "task")
    @classmethod
    def normalize_automation_text(cls, value: str) -> str:
        if not (cleaned := value.strip()):
            raise invalid_argument("Use non-blank automation text.")
        return cleaned

    @model_validator(mode="after")
    def schedules_are_unique(self) -> AutomationDefinitionArguments:
        keys = [
            ("once", item.run_at)
            if item.run_at is not None
            else ("cron", item.cron, item.timezone)
            for item in self.schedules
        ]
        if len(keys) != len(set(keys)):
            raise invalid_argument("Use unique automation schedules.", field="schedules")
        return self


class ListAutomationsArguments(ToolArguments):
    scope: Literal["session", "all"] = Field(default="session", description="Current session by default; all lists the owner's automations across sessions.")
    limit: int = Field(default=20, ge=1, le=50)


class GetAutomationArguments(ToolArguments):
    automation_id: UUID


class CreateAutomationArguments(AutomationDefinitionArguments):
    model_id: UUID | None = Field(default=None, description="Run-only chat model override. Null follows the current effective session model on every run.")


class EditAutomationArguments(AutomationDefinitionArguments):
    automation_id: UUID
    expected_revision: int = Field(ge=1)
    model_id: UUID | None = Field(default=None, description="Run-only chat model override. Null follows the current effective session model on every run.")


class RunAutomationArguments(ToolArguments):
    automation_id: UUID
    expected_revision: int = Field(ge=1)


class DeleteAutomationArguments(RunAutomationArguments):
    pass


class CodingAnalyzeArguments(ToolArguments):
    title: str = Field(min_length=1, max_length=240)
    brief: str = Field(min_length=1, max_length=50_000)


class CodingCreatePlanArguments(ToolArguments):
    title: str = Field(min_length=1, max_length=240)
    markdown: str = Field(min_length=1, max_length=500_000)
    external_session_id: str | None = Field(default=None, min_length=1, max_length=300)


class CodingListPlansArguments(ToolArguments):
    limit: int = Field(default=20, ge=1, le=50)


class CodingEnqueueArguments(ToolArguments):
    plan_ids: list[UUID] = Field(min_length=1, max_length=100)
