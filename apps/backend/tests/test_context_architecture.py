"""Keep the chat projection internal to the context assembly boundary."""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "src" / "mato_loop_backend"


def test_chat_projection_helpers_are_not_called_by_features():
    owner = {
        "ContextProjection": "agent/context.py",
        "model_browser_observations": "agent/context.py",
        "_projection_messages": "agent/context.py",
        "_project_context_updates": "agent/context.py",
        "_project_ephemeral_images": "agent/context.py",
        "_assemble": "agent/context.py",
        "project_fixture": "prompt_eval.py",
        "fit_observations": "agent/turn_context.py",
        "provider_inputs": "agent/turn_context.py",
    }
    violations = []
    for path in ROOT.rglob("*.py"):
        module = path.relative_to(ROOT).as_posix()
        syntax = ast.parse(path.read_text(encoding="utf-8"))
        aliases = {
            name.asname: name.name
            for node in ast.walk(syntax) if isinstance(node, ast.ImportFrom)
            for name in node.names if name.asname and name.name in owner
        }
        for node in ast.walk(syntax):
            if isinstance(node, ast.Call):
                name = getattr(node.func, "attr", getattr(node.func, "id", None))
                name = aliases.get(name, name)
                is_context_method = name != "_assemble" or (
                    isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "ContextManager"
                )
                if name in owner and module != owner[name] and is_context_method:
                    violations.append(f"{module}:{node.lineno}: {name}")
    assert not violations, "Use ContextManager instead of assembling chat messages: " + ", ".join(violations)


def test_standard_eval_uses_prepared_dispatch():
    tree = ast.parse((ROOT / "prompt_eval.py").read_text(encoding="utf-8"))
    case = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "_request_case")
    dispatch = next(node for node in case.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "complete")
    standard = dispatch.body[0]
    assert isinstance(standard, ast.If) and isinstance(standard.test, ast.Name) and standard.test.id == "production_layout"
    calls = [node for statement in standard.body for node in ast.walk(statement) if isinstance(node, ast.Call)]
    assert not {getattr(call.func, "id", getattr(call.func, "attr", "")) for call in calls} & {"ProviderRequest", "chat_completions"}
    assert any(ast.unparse(call.func) == "ProviderService.complete"
               and any(keyword.arg == "prepared_request" for keyword in call.keywords) for call in calls)
