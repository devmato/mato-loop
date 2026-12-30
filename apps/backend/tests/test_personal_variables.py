import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError

import mato_loop_backend.personal_variables as personal_variables
from mato_loop_backend.group_access import NO_ACCESS
from mato_loop_backend.models import Credential
from mato_loop_backend.permissions.policy import (
    PermissionDecision,
    PermissionPolicy,
    personal_variable_access_permission,
    session_grant_matches_request,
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


async def test_saved_reference_is_inert_after_group_revocation(monkeypatch):
    monkeypatch.setattr(personal_variables, "group_access", AsyncMock(return_value=NO_ACCESS))
    db = AsyncMock()
    variable = Credential(id=uuid4(), user_id=uuid4())
    db.scalar.return_value = variable
    assert await personal_variables.get_personal_variable(db, variable.user_id, variable.id) is None


def test_personal_variable_description_is_optional_and_normalized() -> None:
    assert normalize_personal_variable_description(None) is None
    assert normalize_personal_variable_description("   ") is None
    assert normalize_personal_variable_description("  Deployment token  ") == (
        "Deployment token"
    )
    with pytest.raises(PersonalVariableError):
        normalize_personal_variable_description("x" * 501)


@pytest.mark.parametrize("protected", [False, True])
@pytest.mark.parametrize(("mode", "trust", "granted", "policy", "expected"), [
    (None, "private", False, "auto", "ask"),
    ("private_models", "private", False, "ask", "allow"),
    ("private_models", "public", False, "ask", "ask"),
    ("private_models", "public", True, "ask", "allow"),
    ("all_models", "public", False, "ask", "allow"),
    ("all_models", "private", True, "disabled", "deny"),
])
async def test_variable_access_is_scoped_to_mode_trust_and_grant(protected, mode, trust, granted, policy, expected):
    session = SimpleNamespace(id=uuid4(), user_id=uuid4())
    metadata = dict.fromkeys(("secret",), protected)
    metadata["automatic_access"] = mode
    variable = Credential(id=uuid4(), user_id=session.user_id, label="VALUE", metadata_json=metadata)
    request = personal_variable_access_permission([variable])
    grant, = request.effective_session_grants
    db = AsyncMock()
    db.scalars.return_value = Mock(all=lambda: [variable])
    db.execute.return_value = Mock(all=lambda: [(grant.resource_type, grant.resource_scope)] if granted else [])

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


@pytest.mark.parametrize(("lookup", "expected"), [
    ({"query": "  GIT.EXAMPLE.ORG  "}, (0, 3)),
    ({"query": "example_org"}, (1,)),
    ({"query": "unmatched"}, ()),
    ({"name": "FORGEJO_HOST"}, (3,)),
])
async def test_variable_read_authorizes_only_requested_entries_together(monkeypatch, lookup, expected):
    owner = uuid4()
    variables = [
        Credential(id=uuid4(), user_id=owner, label=name, metadata_json={"secret": True, "description": description})
        for name, description in (
            ("FORGEJO_WORK_TOKEN", "URL: https://git.example.org"),
            ("FORGEJO_TOKEN_EXAMPLE_ORG", None),
            ("UNRELATED_TOKEN", "Another service"),
            ("FORGEJO_HOST", "Host for git.example.org"),
        )
    ]
    variables[3].metadata_json["secret"] = False
    context = SimpleNamespace(
        db=AsyncMock(), session=SimpleNamespace(user_id=owner),
    )
    context.db.scalars.return_value = Mock(all=Mock(return_value=variables))
    context.db.scalar.return_value = variables[3]
    allow = AsyncMock(return_value=True)
    monkeypatch.setattr(interaction.tools_access, "allow", allow)

    def read(variable):
        assert variable is variables[3], "Nonmatching or secret value decrypted"
        return {"value": "fixture host"}

    monkeypatch.setattr(personal_variables, "read_credential", read)

    result = await interaction._variable_read(VariableReadArguments(**lookup), context)

    matches = [variables[index] for index in expected]
    assert ([item["name"] for item in json.loads(result.content)["variables"]], allow.await_count,
            sorted((scope.resource_type, scope.resource_scope)
                   for call in allow.await_args_list for scope in call.args[1].effective_session_grants)) == (
        [variable.label for variable in matches], int(bool(matches)),
        sorted(("personal_variable" if variable is variables[3] else "personal_secret", str(variable.id))
               for variable in matches),
    )


async def test_variable_grant_only_covers_the_exact_entry_and_classification():
    session = SimpleNamespace(id=uuid4(), user_id=uuid4())
    matched, other = [
        Credential(id=uuid4(), user_id=session.user_id, label=name, metadata_json={})
        for name in ("MATCH", "OTHER")
    ]
    match_request = personal_variable_access_permission([matched])
    session_grant, = match_request.effective_session_grants
    db = AsyncMock()
    db.scalars.side_effect = [Mock(all=lambda: [matched]), Mock(all=lambda: [other])]
    db.execute.return_value = Mock(all=lambda: [(session_grant.resource_type, session_grant.resource_scope)])
    legacy = replace(match_request, resource_type="personal_variable_collection", resource_scope=str(session.user_id))
    assert (
        [
            await PermissionPolicy.evaluate(db, session, request, Mock(), ToolExecutionPolicy.ASK)
            for request in (match_request, personal_variable_access_permission([other]), legacy)
        ],
        session_grant_matches_request(
            match_request.capability, match_request.resource_type, match_request.resource_scope,
            replace(session_grant, resource_type="personal_secret"),
        ),
    ) == ([PermissionDecision.ALLOW, PermissionDecision.ASK, PermissionDecision.DENY], False)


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


@pytest.mark.parametrize("protected", [False, True])
async def test_variable_access_mode_can_change_without_replacing_value(monkeypatch, protected):
    flags = dict.fromkeys(('secret',), protected)
    variable = Credential(id=uuid4(), user_id=uuid4(), label='TOKEN',
                          encrypted_payload=b'encrypted', metadata_json=flags)
    db = AsyncMock()
    db.scalar.side_effect = [variable.user_id, variable, None]
    read = Mock(side_effect=AssertionError) if protected else Mock(return_value={"value": "fixture value"})
    monkeypatch.setattr(personal_variables, 'read_credential', read)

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
