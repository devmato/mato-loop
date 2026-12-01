import importlib.util
from pathlib import Path

from mato_loop_backend.providers.base import ToolCall

spec = importlib.util.spec_from_file_location(
    "tool_latency_eval", Path(__file__).resolve().parents[3] / "scripts/tool-latency-eval.py",
)
evaluation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluation)


async def test_synthetic_tool_results_and_answer_scoring():
    calls = [ToolCall("1", "list_mail", {}), ToolCall("2", "read_thread", {"id": "M-01"})]
    baseline, _ = await evaluation.simulate_calls(calls, False, 4)
    rich, _ = await evaluation.simulate_calls(calls, True, 8)
    assert (
        "lastSender" not in baseline[0]["messages"][0]
        and rich[0]["messages"][0]["lastSender"] == baseline[1]["lastSender"]
        and evaluation.score('{"answerIds":["M-01","M-03"],"unverifiedIds":[]}')
        and not evaluation.score('{"answerIds":["M-01"],"unverifiedIds":[]}')
    )
