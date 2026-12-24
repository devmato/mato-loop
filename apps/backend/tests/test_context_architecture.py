"""Check chat entry points. Runtime and serialized-request tests cover their data contracts."""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "src" / "mato_loop_backend"
CONTEXT, TURN, MODEL = "agent/context.py", "agent/turn_context.py", "agent/model_turn.py"
PROJECTION, SERVICE, EVAL = "agent/projection.py", "providers/service.py", "prompt_eval.py"
TRANSPORTS = {"providers/adapters.py", "providers/codex/adapter.py", "providers/github_copilot/adapter.py"}
HELPERS = {
    "agent/media_model_helpers.py", "agent/summarization.py", "agent/titles.py", "api/routes/providers.py",
    "memory/dreaming.py", "memory/session_summaries.py", "providers/adaptive_classifier.py", "browser_perf_eval.py",
    "voice/controller.py",
}
CALLERS = {
    "ProviderService.complete_chat": {MODEL, EVAL},
    "ProviderService._dispatch": {SERVICE},
    "ProviderService.complete": HELPERS,
    "ProviderService.prepare_request": {TURN, "agent/summarization.py", EVAL, SERVICE},
    "_provider_projection": {SERVICE},
    "PreparedRequest": {SERVICE},
    "ProviderRequest": {SERVICE},
    "adapter.operation": {SERVICE},
    "chat_completions": TRANSPORTS,
    "responses_api": TRANSPORTS,
    "commit_context": {MODEL},
    "ContextManager.build": {TURN},
    "ContextManager.fit_observations": {TURN},
    "ContextProjection": {CONTEXT, EVAL},
    "ContextManager.seal_chat": {TURN, EVAL},
    "ContextManager.provider_inputs": {CONTEXT, SERVICE},
    "ContextManager.turn_history": {"agent/loop.py"},
    "ContextManager.render_provider_messages": {SERVICE},
    "ContextManager.project_fixture": {EVAL},
    "ContextManager.rebind_fork": {"sessions/fork.py"},
    "ContextManager.fork_history": {"sessions/fork.py"},
    "_safe_tool_arguments": {"agent/run_support.py"},
    "tool_call_fields": {"agent/loop.py", "agent/run_support.py", "permissions/requests.py"},
    "cache_diagnostics.observe": {SERVICE},
    "latest_checkpoint": {CONTEXT, "agent/history_loading.py"},
    **dict.fromkeys((
        "ContextManager._assemble", "ContextManager.stage_snapshot", "ContextManager.select_history", "ContextHistory",
        "_SealedChat", "_repair_tool_pairs", "model_browser_observations", "compaction_messages", "_model_order",
        "render_record", "render_tool_output", "render_profile", "replay_context", "retain_tool_result", "retained_tool_result",
        "freeze_turn_context", "record_context_updates", "record_media_evictions", "replay_sources",
        "_project_context_updates", "runtime_context_message", "transmitted_context_updates",
    ), {CONTEXT}),
}
REQUIRED = {
    CONTEXT: {"_SealedChat", "freeze_turn_context", "render_record", "render_profile", "retained_tool_result"},
    TURN: {"ContextManager.seal_chat", "ProviderService.prepare_request"},
    MODEL: {"ProviderService.complete_chat", "commit_context"},
    SERVICE: {"validate_tool_calls", "ContextManager.render_provider_messages", "cache_diagnostics.observe"},
    EVAL: {"ProviderService.prepare_request", "ContextManager.seal_chat", "ProviderService.complete_chat"},
    "agent/loop.py": {"resolve_tool_call", "tool_call_fields"},
    "agent/run_support.py": {"tool_call_fields", "_safe_tool_arguments"},
    "permissions/requests.py": {"tool_call_fields"},
}


def _eval_paths(tree):
    """Only the non-production fallback may construct and send a raw request."""
    case = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "_request_case")
    dispatch = next(n for n in case.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "complete")
    standard, fallback = dispatch.body
    assert isinstance(standard, ast.If) and isinstance(standard.test, ast.Name) and standard.test.id == "production_layout"
    assert isinstance(standard.body[-1], ast.Return) and isinstance(fallback, ast.Return)
    return set(ast.walk(standard)), set(ast.walk(fallback))


def _violations(module, source, *, required=()):
    tree = ast.parse(source, filename=module)
    standard, fallback = _eval_paths(tree) if module == EVAL else (set(), set())
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for item in node.names:
                if item.name == "operation" and "providers" in (node.module or "").split("."):
                    aliases[item.asname or item.name] = "adapter.operation"
                elif item.asname:
                    aliases[item.asname] = item.name

    def symbol(expr):
        if isinstance(expr, ast.Name):
            return aliases.get(expr.id, expr.id)
        if isinstance(expr, ast.Attribute):
            owner = symbol(expr.value)
            if expr.attr == "operation" and owner in {"adapter", "anthropic", "PROVIDER_ADAPTERS"}:
                return "adapter.operation"
            if owner in {"ContextManager", "ProviderService", "cache_diagnostics"}:
                return f"{owner}.{expr.attr}"
            return expr.attr
        return None

    calls, violations = set(), []
    dispatch = {child for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "dispatch"
                for child in ast.walk(n)} if module == MODEL else set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            value = symbol(node.value)
            for target in node.targets:
                if isinstance(target, ast.Name) and (value in CALLERS or value in {"ContextManager", "ProviderService"}):
                    aliases[target.id] = value
        if not isinstance(node, ast.Call):
            continue
        name = symbol(node.func)
        if name in {"to_thread", "partial"} and node.args:
            name = symbol(node.args[0])
        if node in fallback and name in {"ProviderRequest", "chat_completions"}:
            continue
        if module != EVAL or node in standard:
            calls.add(name)
        if name in CALLERS and module not in CALLERS[name]:
            violations.append(f"{module}:{node.lineno}: unexpected caller of {name}")
        if name == "commit_context" and node not in dispatch:
            violations.append(f"{module}:{node.lineno}: context commit outside dispatch")
        if name == "ProviderService.complete_chat":
            args = {kw.arg: ast.unparse(kw.value) for kw in node.keywords if kw.arg}
            callback = "prepared.commit_context" if module == EVAL else "dispatch"
            if args.get("prepared_request") != "prepared" or args.get("before_transport") != callback:
                violations.append(f"{module}:{node.lineno}: missing prepared dispatch")
    return violations + [f"{module}: missing {name}" for name in set(required) - calls]


def test_chat_entry_points():
    violations = []
    for path in ROOT.rglob("*.py"):
        module = path.relative_to(ROOT).as_posix()
        violations.extend(_violations(module, path.read_text(encoding="utf-8"), required=REQUIRED.get(module, ())))
    assert not violations, "\n".join(violations)


@pytest.mark.parametrize("module, source", [
    ("tools/feature.py", "from providers import ProviderService as P; P.prepare_request()"),
    ("agent/feature.py", "asyncio.to_thread(ContextManager._assemble, records)"),
    ("agent/loop.py", "ContextManager.stage_snapshot(metadata, row, key, text)"),
    ("agent/loop.py", "support._safe_tool_arguments(name, args)"),
    (MODEL, "cache_diagnostics.observe(scope, body, usage)"),
    (PROJECTION, "retained_tool_result(message, record, target, 'skill result')"),
    ("agent/feature.py", "ProviderRequest(messages=messages)"),
    (MODEL, "ProviderService.complete(db, prepared_request=prepared, before_transport=dispatch)"),
    (MODEL, "ProviderService.complete_chat(db, prepared_request=prepared, before_transport=None)"),
])
def test_guard_rejects_bypasses(module, source):
    assert _violations(module, source)
