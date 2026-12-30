#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

compose() {
    "$PROJECT_ROOT/scripts/dev.sh" compose "$@"
}

usage() {
    printf '%s\n' \
        "Usage: ./scripts/eval.sh <target> [args]" \
        "" \
        "Targets:" \
        "  prompts              Run serial live prompt evaluations" \
        "  memory-extraction    Compare task exclusions while retaining durable memories" \
        "  automation-permissions Compare automation permission prompts (20-minute limit)" \
        "  tool-contracts       Compare OpenCode names, reason fields, and permission behavior" \
        "  tool-discovery       Compare full schemas, selective loading, and a stable dispatcher" \
        "  context-search       Evaluate implemented cross-session recall tools" \
        "  project-context      Evaluate project-first recall and result paging" \
        "  session-summary      Compare native retrieval with source-linked session summaries" \
        "  session-cache        Evaluate cache reuse across real sessions" \
        "  context-budget       Measure Build context budgeting against dev Radiance" \
        "  file-tools           Accept file mutations, repair presentation, and cache reuse in a real session" \
        "  coding-comparison    Compare persisted coding-run artifacts" \
        "  browser-performance  Compare synthetic browser tool contracts (requires a running backend)" \
        "  shell-decider        Evaluate shell classification models, including Qwen and teacher experiments" \
        "  voice-latency        Compare realtime speech strategies using synthetic text and mock tasks" \
        "  voice-dialogue       Exercise live voice routes with synthetic callers in an isolated dev stack" \
        "  tool-latency         Compare synthetic mail evidence and provider cache boundaries" \
        "" \
        "Use <target> --help for evaluator-specific options."
}

case "${1:-}" in
    tool-discovery) shift; compose run --rm --no-deps --env MATO_LOOP_EVAL_COMMIT="$(git -C "$PROJECT_ROOT" rev-parse HEAD)" backend uv run python /workspace/scripts/tool-discovery-eval.py "$@" ;;
    tool-contracts) shift; compose run --rm --no-deps --env MATO_LOOP_EVAL_COMMIT="$(git -C "$PROJECT_ROOT" rev-parse HEAD)" backend uv run python /workspace/scripts/tool-contracts-eval.py "$@" ;;
    context-search) shift; compose run --rm --no-deps --env MATO_LOOP_EMBEDDING_ENABLED=true --env MATO_LOOP_EVAL_COMMIT="$(git -C "$PROJECT_ROOT" rev-parse HEAD)" backend uv run python /workspace/scripts/context-search-eval.py "$@" ;;
    project-context) shift; compose run --rm --no-deps --env MATO_LOOP_EMBEDDING_ENABLED=true backend uv run python /workspace/scripts/project-context-eval.py "$@" ;;
    session-summary) shift; compose run --rm --no-deps --env MATO_LOOP_EMBEDDING_ENABLED=true --env MATO_LOOP_EVAL_COMMIT="$(git -C "$PROJECT_ROOT" rev-parse HEAD)" backend uv run python /workspace/scripts/session-summary-eval.py "$@" ;;
    automation-permissions) shift; compose run --rm --no-deps backend uv run python /workspace/scripts/automation-permissions-eval.py "$@" ;;
    prompts) shift; compose run --rm --no-deps backend uv run python -m mato_loop_backend.prompt_eval "$@" ;;
    memory-extraction) shift; compose run --rm --no-deps backend uv run python /workspace/scripts/memory-extraction-eval.py "$@" ;;
    session-cache) shift; compose exec -T backend uv run --no-sync python -m mato_loop_backend.session_cache_eval "$@" ;;
    context-budget) shift; compose exec -T backend uv run --no-sync python /workspace/scripts/context-budget-eval.py "$@" ;;
    file-tools) shift; compose run --rm --no-deps backend uv run python /workspace/scripts/file-tools-eval.py "$@" ;;
    coding-comparison) shift; compose run --rm --no-deps backend uv run python -m mato_loop_backend.coding_eval "$@" ;;
    browser-performance) shift; compose exec -T backend /opt/mato-loop/backend/venv/bin/python -B -m mato_loop_backend.browser_perf_eval "$@" ;;
    shell-decider) shift; compose -f docker-compose.eval.yaml run --build --rm --no-deps shell-decider-eval "$@" ;;
    voice-latency) shift; compose exec -T backend uv run --no-sync python /workspace/scripts/voice-latency-eval.py "$@" ;;
    voice-dialogue)
        shift
        deps=()
        for arg in "$@"; do
            if [[ "$arg" == --openai ]]; then deps=(--with aiortc==1.14.0); fi
        done
        compose exec -T backend uv run --no-sync "${deps[@]}" python -Bu /workspace/scripts/voice-dialogue.py "$@"
        ;;
    tool-latency) shift; compose exec -T backend uv run --no-sync python /workspace/scripts/tool-latency-eval.py "$@" ;;
    help|-h|--help|'') usage ;;
    *) usage >&2; exit 1 ;;
esac
