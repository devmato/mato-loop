import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError

import mato_loop_backend.personal_variables as personal_variables
from mato_loop_backend.models import Credential
from mato_loop_backend.permissions.policy import (
    PermissionDecision,
    PermissionPolicy,
    personal_secrets_permission,
)
from mato_loop_backend.personal_variables import (
    PersonalVariableError,
    normalize_personal_variable_description,
    personal_variable_payload,
)
from mato_loop_backend.settings import ToolExecutionPolicy, TrustLevel
from mato_loop_backend.tools import interaction
from mato_loop_backend.tools.arguments import (
    ProtectedQuestionArguments,
    ShellRunArguments,
    VariableReadArguments,
    validate_protected_question_answers,
)


def test_personal_variable_payload_never_reads_or_returns_secret(monkeypatch) -> None:
    variable = Credential(
        id=uuid4(),
        user_id=uuid4(),
        kind="personal_variable",
        label="API_TOKEN",
        encrypted_payload=b"encrypted",
        metadata_json={"secret": True, "description": "Token for deployments"},
    )
    def read(_variable):
        raise AssertionError("secret decrypted")

    monkeypatch.setattr("mato_loop_backend.personal_variables.read_credential", read)

    assert personal_variable_payload(variable) == {
        "id": str(variable.id),
        "name": "API_TOKEN",
        "description": "Token for deployments",
        "secret": True,
    }


def test_personal_variable_description_is_optional_and_normalized() -> None:
    assert normalize_personal_variable_description(None) is None
    assert normalize_personal_variable_description("   ") is None
    assert normalize_personal_variable_description("  Deployment token  ") == (
        "Deployment token"
    )
    with pytest.raises(PersonalVariableError):
        normalize_personal_variable_description("x" * 501)


@pytest.mark.parametrize(("mode", "trust", "granted", "policy", "expected"), [
    (None, "private", False, "auto", "ask"),
    ("private_models", "private", False, "ask", "allow"),
    ("private_models", "public", False, "ask", "ask"),
    ("private_models", "public", True, "ask", "allow"),
    ("all_models", "public", False, "ask", "allow"),
    ("all_models", "private", True, "disabled", "deny"),
])
async def test_secret_access_is_scoped_to_mode_trust_and_grant(mode, trust, granted, policy, expected):
    session = SimpleNamespace(id=uuid4(), user_id=uuid4())
    variable = Credential(id=uuid4(), user_id=session.user_id, label="TOKEN",
                          metadata_json=dict(secret=True, automatic_access=mode))
    other_scope = str(uuid4())
    db = AsyncMock()
    db.scalars.side_effect = [
        Mock(all=Mock(return_value=[variable])),
        Mock(all=Mock(return_value=[str(variable.id)] if granted else [other_scope])),
    ]
    request = personal_secrets_permission({variable.id: variable.label})

    decision = await PermissionPolicy.evaluate(
        db, session, request, Mock(), ToolExecutionPolicy(policy), trust_level=TrustLevel(trust),
    )

    assert decision == PermissionDecision(expected)


@pytest.mark.parametrize("variants", [(), ("API_TOKEN_WORK",)])
async def test_variable_read_prefix_returns_only_secret_family_with_descriptions(monkeypatch, variants):
    user_id = uuid4()
    names = ("api_token", *variants)
    variables = [
        Credential(
            id=uuid4(), user_id=user_id, label=name,
            metadata_json={"secret": name != "API_TOKEN_PLAIN", "description": f"Scope for {name}"},
        )
        for name in (*names, "API_TOKENS", "APIFTOKEN_WORK", "API_TOKEN_PLAIN")
    ]
    db = AsyncMock()
    db.scalars.return_value = Mock(all=Mock(return_value=variables))
    context = SimpleNamespace(db=db, session=SimpleNamespace(user_id=user_id))
    monkeypatch.setattr(interaction.tools_access, "allow", AsyncMock(return_value=True))
    read = Mock(side_effect=AssertionError("credential value read during prefix search"))
    monkeypatch.setattr(personal_variables, "read_credential", read)

    result = await interaction._variable_read(VariableReadArguments(prefix="API_TOKEN"), context)

    assert json.loads(result.content)["variables"] == [
        {"id": str(variable.id), "valueRef": str(variable.id), "name": variable.label,
         "description": f"Scope for {variable.label}", "secret": True}
        for variable in variables[:len(names)]
    ]


def test_variable_read_rejects_combining_name_and_prefix():
    with pytest.raises(ValidationError, match="Use either name or prefix, not both"):
        VariableReadArguments(name="API_TOKEN_WORK", prefix="API_TOKEN")


@pytest.mark.parametrize("stored_secret", [False, True])
async def test_variable_rename_preserves_value_without_implicitly_revealing_secrets(monkeypatch, stored_secret):
    variable = Credential(id=uuid4(), user_id=uuid4(), label="OLD", metadata_json={"secret": stored_secret})
    db = AsyncMock()
    db.scalar.side_effect = [variable.user_id, variable, None]
    monkeypatch.setattr(personal_variables, "read_credential", lambda _variable: {"value": "existing-value"})
    store = AsyncMock()
    monkeypatch.setattr(personal_variables, "store_credential", store)
    if stored_secret:
        with pytest.raises(PersonalVariableError, match="personalVariable.valueRequired"):
            await personal_variables.update_personal_variable(
                db, variable.user_id, variable.id, name="NEW", value=None, secret=False,
            )
    else:
        await personal_variables.update_personal_variable(
            db, variable.user_id, variable.id, name="NEW", value=None, secret=False,
        )
        assert variable.label == "NEW"
        store.assert_not_awaited()


async def test_secret_access_mode_can_change_without_replacing_value(monkeypatch):
    flags = dict.fromkeys(('secret',), True)
    variable = Credential(id=uuid4(), user_id=uuid4(), label='TOKEN',
                          encrypted_payload=b'encrypted', metadata_json=flags)
    db = AsyncMock()
    db.scalar.side_effect = [variable.user_id, variable, None]
    monkeypatch.setattr(personal_variables, 'read_credential', Mock(side_effect=AssertionError))

    await personal_variables.update_personal_variable(
        db, variable.user_id, variable.id, name=variable.label, value=None,
        automatic_access='private_models', **flags,
    )

    assert (variable.encrypted_payload, personal_variable_payload(variable, include_access=True)['automatic_access']) == (
        b'encrypted', 'private_models',
    )


def test_protected_answers_preserve_exact_value() -> None:
    questions = ProtectedQuestionArguments.model_validate(
        {
            "questions": [
                {
                    "id": "value",
                    "header": "Secret",
                    "question": "Enter the value",
                    "type": "password",
                    "save_proposal": {
                        "name": "API_TOKEN",
                        "description": "Token for deployments",
                        "secret": True,
                        "action": "create",
                        "trust_level": "public",
                    },
                }
            ]
        }
    )

    assert validate_protected_question_answers(
        questions, {"value": ["  exact value  "]}
    ) == {"value": ["  exact value  "]}


def test_one_time_protected_answers_support_visible_and_masked_values() -> None:
    questions = ProtectedQuestionArguments.model_validate(
        {
            "questions": [
                {
                    "id": "SSH_USERNAME",
                    "header": "Username",
                    "question": "Enter username",
                    "type": "value",
                    "one_time": True,
                },
                {
                    "id": "SSH_PASSWORD",
                    "header": "Password",
                    "question": "Enter password",
                    "type": "password",
                    "one_time": True,
                },
            ]
        }
    )

    assert validate_protected_question_answers(
        questions,
        {"SSH_USERNAME": [" user "], "SSH_PASSWORD": [" password "]},
    ) == {"SSH_USERNAME": [" user "], "SSH_PASSWORD": [" password "]}

    with pytest.raises(ValueError, match="one answer per item"):
        validate_protected_question_answers(
            questions, {"SSH_PASSWORD": [" password "]}
        )


def test_shell_environment_accepts_references_but_rejects_host_names() -> None:
    reference = uuid4()
    assert ShellRunArguments(
        command="env", environment={"API_TOKEN": reference}
    ).environment == {"API_TOKEN": reference}
    session_reference = f"session-secret:{uuid4()}"
    assert ShellRunArguments(
        command="env", environment={"API_TOKEN": session_reference}
    ).environment == {"API_TOKEN": session_reference}

    for name in ("PATH", "LD_PRELOAD", "GIT_CONFIG_COUNT"):
        with pytest.raises(ValidationError):
            ShellRunArguments(command="env", environment={name: reference})
