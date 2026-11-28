"""Validate native tool-call history without replaying or inventing observations."""
from __future__ import annotations

from copy import deepcopy
import re

from .common import parse_json, require


def _calls(message: dict, seen: set[str]) -> set[str]:
    calls = message.get("tool_calls")
    actions = message.get("extra", {}).get("actions")
    require(isinstance(calls, list) and calls and isinstance(actions, list)
            and len(actions) == len(calls), "assistant turn needs matching native calls/actions")
    ids = set()
    for call, action in zip(calls, actions):
        require(isinstance(call, dict) and call.get("type") == "function", "unsupported tool call")
        call_id = call.get("id")
        require(isinstance(call_id, str) and call_id and call_id not in seen,
                "missing or reused tool-call ID")
        function = call.get("function")
        require(isinstance(function, dict) and function.get("name") == "bash"
                and isinstance(function.get("arguments"), str), "only native bash calls are supported")
        arguments = parse_json(function["arguments"])
        require(isinstance(arguments, dict) and set(arguments) == {"command"}
                and isinstance(arguments["command"], str) and arguments["command"],
                "invalid bash action arguments")
        require(action == {"command": arguments["command"], "tool_call_id": call_id},
                "saved native action differs from its tool call")
        ids.add(call_id)
        seen.add(call_id)
    return ids


def _observation(message: dict, pending: set[str]) -> None:
    call_id = message.get("tool_call_id")
    require(isinstance(call_id, str) and call_id in pending, "orphan or duplicate tool observation")
    require("content" in message and not message.get("tool_calls")
            and not message.get("extra", {}).get("actions"), "invalid tool observation")
    pending.remove(call_id)


def _validate_prefix(messages: list[dict], seen: set[str]) -> None:
    pending: set[str] = set()
    for index, message in enumerate(messages):
        require(isinstance(message, dict) and isinstance(message.get("extra", {}), dict),
                "invalid native message")
        role = message.get("role")
        if role == "tool":
            _observation(message, pending)
            continue
        require(not pending, "tool calls are pending before the next conversational turn")
        require(role in {"system", "user", "assistant"}, "exit or unsupported role in working prefix")
        require(not message.get("tool_call_id"), "tool result ID on a non-tool message")
        if role == "assistant":
            pending = _calls(message, seen)
        else:
            require(not message.get("tool_calls") and not message.get("extra", {}).get("actions"),
                    "actions on a non-assistant message")
            require(role != "system" or index == 0, "unexpected later system message")
    require(not pending, "working prefix ends with pending tool calls")


def normalize_history(trajectory: dict, submission: str | None = None) -> dict:
    """Return a valid *historical* prefix and terminal accounting, not a checkpoint.

    Native step executes actions sequentially and only saves observations after the
    entire batch. Submitted interrupts that batch, so even earlier actions in the
    terminal batch may have run without any saved result. Strip the WHOLE turn.
    """
    messages = trajectory.get("messages")
    require(isinstance(messages, list) and len(messages) >= 4
            and all(isinstance(m, dict) for m in messages), "missing native initial/history messages")
    require(messages[0].get("role") == "system" and messages[1].get("role") == "user",
            "native history must begin with system and task user messages")
    require(all(isinstance(m.get("extra", {}), dict) for m in messages), "invalid message extras")
    for message in messages:
        content = message.get("content")
        require("content" in message and (isinstance(content, (str, list))
                or (message.get("role") == "assistant" and content is None)), "invalid native message content")
    require(all(not ({"exit_status", "submission"} & m.get("extra", {}).keys()) for m in messages[:-1]),
            "exit metadata occurs outside the final exit")
    terminal = messages[-1]
    extra = terminal.get("extra", {})
    expected = trajectory.get("info", {}).get("submission") if submission is None else submission
    require(isinstance(expected, str) and terminal.get("role") == "exit"
            and extra.get("exit_status") == "Submitted" and extra.get("submission") == expected,
            "terminal exit is not the matching Submitted patch")
    require(terminal.get("content") == expected, "Submitted exit content differs from submission")
    indices = [i for i, m in enumerate(messages[:-1]) if m.get("role") == "assistant"]
    require(indices, "no native terminal assistant turn")
    cut = indices[-1]
    prefix = messages[:cut]
    require(len(prefix) >= 2, "submission removal would remove initial task context")
    seen: set[str] = set()
    _validate_prefix(prefix, seen)
    pending = _calls(messages[cut], seen)
    for message in messages[cut + 1:-1]:
        require(message.get("role") == "tool", "unexpected message after terminal assistant turn")
        _observation(message, pending)
    require(not terminal.get("tool_calls") and not terminal.get("tool_call_id"), "invalid terminal exit")
    return {
        "messages": deepcopy(prefix),
        "terminal_assistant_index": cut,
        "original_message_count": len(messages),
        "working_prefix_message_count": len(prefix),
        "stripped_message_count": len(messages) - cut,
        "stripped_model_response_count": 1,
        "terminal_batch_tool_count": len(messages[cut]["tool_calls"]),
        "terminal_batch_observations_not_saved": bool(pending),
        "terminal_batch_saved_observation_count": len(messages) - cut - 2,
        "historical_commands_replayed": False,
    }


def validate_initial_task(trajectory: dict, task: dict) -> str:
    """Exactly render the native task-only Jinja subset, without importing Jinja.

    Other templates are ineligible rather than guessed. Native Jinja removes one
    final template newline; inserted task text is not stripped or normalized.
    """
    config = trajectory["info"]["config"]["agent"]
    template = config.get("instance_template")
    require(isinstance(template, str) and template, "missing native task template")
    template = template.replace("\r\n", "\n").replace("\r", "\n")
    pattern = r"\{\{\s*task\s*\}\}"
    require(re.search(pattern, template) is not None, "task template does not reference the public task")
    residue = re.sub(pattern, "", template)
    require(not any(marker in residue for marker in ("{{", "}}", "{%", "{#")),
            "task template cannot be verified with the safe native subset")
    if template.endswith("\n"):
        template = template[:-1]
    rendered = re.sub(pattern, lambda _: task["problem_statement"], template)
    require(trajectory["messages"][1].get("content") == rendered,
            "source initial user task does not match the safe prepared task")
    system = config.get("system_template")
    require(isinstance(system, str) and system and not any(
        marker in system for marker in ("{{", "{%", "{#")
    ), "unsupported native initial system template")
    system = system.replace("\r\n", "\n").replace("\r", "\n")
    require(trajectory["messages"][0].get("content") == system.removesuffix("\n"),
            "source initial system does not match its native template")
    return "exact_native_task_template_subset"
