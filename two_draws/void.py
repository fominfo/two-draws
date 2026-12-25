"""Did one review measure what it was meant to? Read from the trial's own stream, before anything is scored."""
import json
import pathlib
import re
from datetime import datetime

from . import plan


def events(path):
    out = []
    for line in path.read_text(errors="replace").splitlines():
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            out.append(value)
    return out


def minutes(result):
    phase = result.get("agent_execution") or {}
    try:
        a, b = (datetime.fromisoformat(phase[k].replace("Z", "+00:00")) for k in ("started_at", "finished_at"))
    except (KeyError, AttributeError, ValueError):
        return None
    return round((b - a).total_seconds() / 60, 2)


def review(trial):
    """One row for a trial folder. `void` is None, or why the review does not count."""
    trial = pathlib.Path(trial)
    try:
        result = json.loads((trial / "result.json").read_text())
    except (OSError, ValueError):
        result = {}
    config = result.get("config") or {}
    arm = str((config.get("agent") or {}).get("model_name") or "").removeprefix("anthropic/")
    level = ((config.get("agent") or {}).get("kwargs") or {}).get("level")
    task = pathlib.Path(str((config.get("task") or {}).get("path") or "")).name
    log = trial / "agent" / "claude-code.txt"
    stream = events(log) if log.is_file() else []
    start = next((e for e in stream if e.get("type") == "system" and e.get("subtype") == "init"), {})
    end = next((e for e in reversed(stream) if e.get("type") == "result"), {})
    # the closing event says "success" for a review an API error cut off; the review's own task does not
    task_ends = [e.get("status") for e in stream if e.get("subtype") == "task_notification"
                 and e.get("summary") == "/code-review"]
    # the reviewer's own session, which names the effort of each answer (the command's text does not: Fable gets the
    # instructions of `high` at `medium` too)
    efforts = {str(e["effort"]) for path in (trial / "agent" / "sessions").rglob("*.jsonl") for e in events(path)
               if e.get("effort")}
    said = [e.get("message") or {} for e in stream if e.get("type") == "assistant"]
    # "<synthetic>" is Claude Code's own notice in a model's place: alone, it means that no model answered
    models = sorted({m["model"] for m in said if m.get("model") and m["model"] != "<synthetic>"})
    tools = sum(1 for m in said for block in m.get("content") or []
                if isinstance(block, dict) and block.get("type") == "tool_use")
    if not task or not arm or not level:
        void = "no trial record"
    elif result.get("exception_info"):
        void = f"harness: {result['exception_info'].get('exception_type', 'exception')}"
    elif not start or not end:
        void = "the stream has no start or no end"
    elif start.get("claude_code_version") != plan.CLAUDE_CODE:
        void = f"Claude Code {start.get('claude_code_version')}"
    elif end.get("is_error") or end.get("subtype") != "success":
        void = f"ended {end.get('subtype')}, error {end.get('api_error_status') or 'unnamed'}"
    elif end.get("local_command") != "code_review":
        void = "not the built-in command"
    elif task_ends[-1:] != ["completed"]:
        void = f"the review ended {task_ends[-1] if task_ends else 'with no status'}"
    elif re.match(r"(API Error|Failed to authenticate)\b", str(end.get("result") or "").strip()):
        void = "an API error for an answer"
    elif models != [arm]:
        void = f"answered by {', '.join(models) or 'no model'}"
    elif efforts != {level}:
        void = f"ran at {', '.join(sorted(efforts)) or 'no recorded effort'}"
    elif not tools:
        void = "no tool was used: the command did not run"
    elif not str(end.get("result") or "").strip():
        void = "an empty answer"
    else:
        void = None
    return dict(trial=trial.name, task=task, model=arm, level=level, void=void, models=models, minutes=minutes(result),
                cost=end.get("total_cost_usd"), usage=end.get("modelUsage") or {}, turns=end.get("num_turns"))


def reviews(job):
    """Every trial folder of a Harbor job."""
    return [review(p) for p in sorted(pathlib.Path(job).iterdir()) if p.is_dir()]
