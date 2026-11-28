"""Offline native REVIEW fixtures, with paired tool calls and original response usage."""
from copy import deepcopy

from . import common, pilot


def assistant(call_id, commands, *, cost=1, cached=50):
    usage = {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}
    if cached is not None:
        usage["prompt_tokens_details"] = {"cached_tokens": cached}
    calls, actions = [], []
    for index, command in enumerate(commands):
        identifier = call_id + str(index)
        calls.append({"id": identifier, "type": "function", "function": {
            "name": "bash", "arguments": common.json_bytes({"command": command}).decode()}})
        actions.append({"command": command, "tool_call_id": identifier})
    return {"role": "assistant", "content": "historical reasoning", "tool_calls": calls,
            "extra": {"actions": actions, "cost_known": True, "cost_usd": cost, "response": {"usage": usage}}}


def native_trajectory(iid):
    config = {"model_type": "free_tier_model.FreeTierModel",
              "model": {"model_name": pilot.MODEL, "model_kwargs": {
                  "max_tokens": 123, "reasoning_effort": "low", "temperature": 0.5,
                  "nested": {"keep": [1]}}},
              "environment_type": "minisweagent.environments.docker.DockerEnvironment",
              "environment": {"image": "local-image"},
              "agent": {"system_template": "Native solver: edit files", "instance_template": "Solve {{ task }}\n"}}
    messages = [{"role": "system", "content": "Native solver: edit files"},
                {"role": "user", "content": "Solve Public issue π"},
                assistant("working", ["printf first", "printf second"]),
                {"role": "tool", "tool_call_id": "working0", "content": "old first"},
                {"role": "tool", "tool_call_id": "working1", "content": "old second"},
                assistant("terminal", ["printf before-submit", "submit"]),
                {"role": "tool", "tool_call_id": "terminal0", "content": "terminal saved result"},
                {"role": "exit", "content": "synthetic A", "extra": {
                    "exit_status": "Submitted", "submission": "synthetic A"}}]
    return {"instance_id": iid, "trajectory_format": "mini-swe-agent-1.1", "messages": messages,
            "info": {"mini_version": "2.4.6", "exit_status": "Submitted", "submission": "synthetic A",
                     "model_stats": {"api_calls": 2}, "config": deepcopy(config)}}
