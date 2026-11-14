"""Multi-turn context and mini-SWE-agent adapters for general project work."""

import asyncio
import json
from urllib.parse import urlsplit

from minisweagent.agents.default import DefaultAgent
from minisweagent.exceptions import FormatError

from sandboxcoder.agent import RemoteModel
from sandboxcoder.chat_tools import READ_TOOLS, WRITE_TOOLS, ChatEnvironment

CHAT_SYSTEM = """You are SandboxCoder, a conversational coding assistant working on a project copy.
Help with the latest user request using the conversation history and actual files in /workspace.
The control host and original user directory are not accessible. Python, git, rg and Node.js
are available; network is disabled. Use the standard library / built-in dependencies unless
the project already supplies what is needed. Do not claim you installed packages or ran tests
unless the tool output shows it. Read relevant files (and AGENTS.md if present) before editing.
Use tools to actually edit files for implementation requests. Preserve unrelated work.
Each tool result is a new observation. Every shell starts at /workspace; file changes persist
within this turn. Successful turns are saved as a new project revision for future messages.
Use the provided function tools to work on files. Call one tool, wait for its result, then
choose the next action. Use finish(answer=...) to return a natural-language final response
or ask a question. Do not describe tool calls as text. Reply in the user's language.
In PLAN mode only list_files, read_file and search are permitted; propose changes without
executing commands or editing. In CODE mode tools are authorized inside the sandbox.
File paths are relative to /workspace. Use an empty path to list the root. Read files before
editing; preserve unrelated content. Never write secrets or dependency caches as source.
Tool messages are brief user-visible progress, not private reasoning. Test claims must be
supported by actual tool output. Keep individual files focused and concise.
"""


def conversation_prompt(project, messages, mode):
    selected, used = [], 0
    for message in reversed(messages[-40:]):
        content = message["content"]
        if used + len(content) > 24000:
            if not selected:
                selected.append({"role": message["role"], "content": content[-20000:]})
            break
        selected.append({"role": message["role"], "content": content})
        used += len(content)
    selected.reverse()
    omitted = len(selected) < len(messages)
    listing = "\n".join(project["files"])[:12000]
    return (
        f"Project: {project['name']}\nRevision: {project['revision']}\nMode: {mode.upper()}\n"
        f"Configured verification command: {project['test_command'] or '(not configured)'}\n"
        f"Current file paths (use tools to inspect contents):\n{listing or '(empty project)'}\n"
        + (
            "Earlier history omitted to fit the context budget. Read files to recover current state.\n"
            if omitted
            else ""
        )
        + "Conversation (latest user message is the current request):\n"
        + json.dumps(selected, ensure_ascii=False)
    )


class ChatModel(RemoteModel):
    max_output_tokens = 8192

    def prepare_payload(self, payload):
        payload.pop("response_format", None)
        shapes = {
            "list_files": ({"path": "string"}, []),
            "read_file": (
                {"path": "string", "start_line": "integer", "end_line": "integer"},
                ["path"],
            ),
            "search": ({"query": "string", "path": "string"}, ["query"]),
            "write_file": ({"path": "string", "content": "string"}, ["path", "content"]),
            "edit_file": (
                {"path": "string", "old": "string", "new": "string"},
                ["path", "old", "new"],
            ),
            "delete_file": ({"path": "string"}, ["path"]),
            "shell": ({"command": "string"}, ["command"]),
            "finish": ({"answer": "string"}, ["answer"]),
        }
        payload["tools"] = []
        for name, (fields, required) in shapes.items():
            properties = {key: {"type": kind} for key, kind in fields.items()}
            if name != "finish":
                properties["message"] = {"type": "string", "description": "Brief progress update"}
            payload["tools"].append(
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": "Return final answer"
                        if name == "finish"
                        else name.replace("_", " "),
                        "parameters": {
                            "type": "object",
                            "properties": properties,
                            "required": required,
                            "additionalProperties": False,
                        },
                    },
                }
            )
        payload["tool_choice"] = "required"
        payload["parallel_tool_calls"] = False
        if urlsplit(self.settings.base_url).hostname == "api.deepseek.com":
            payload["thinking"] = {"type": "disabled"}
        return payload

    def response_content(self, data):
        message = data["choices"][0]["message"]
        calls = message.get("tool_calls")
        if calls:
            if len(calls) != 1:
                return "{}"
            function = calls[0].get("function", {})
            name = function.get("name")
            try:
                action = json.loads(function["arguments"])
                if not isinstance(action, dict):
                    return "{}"
                if name in READ_TOOLS | WRITE_TOOLS:
                    action["tool"] = name
                elif name != "finish":
                    return "{}"
                return json.dumps(action, ensure_ascii=False)
            except (ValueError, KeyError, TypeError):
                return "{}"
        return message.get("content")

    def query(self, messages):
        content = asyncio.run(self._request(messages))
        try:
            action = json.loads(content)
            if not isinstance(action, dict):
                raise TypeError()
            if "answer" in action:
                if (
                    set(action) != {"answer"}
                    or not isinstance(action["answer"], str)
                    or not action["answer"].strip()
                    or len(action["answer"]) > 20000
                ):
                    raise ValueError()
            elif action.get("tool") not in READ_TOOLS | WRITE_TOOLS:
                raise ValueError()
            if "message" in action and (
                not isinstance(action["message"], str) or len(action["message"]) > 1000
            ):
                raise ValueError()
        except (TypeError, ValueError) as exc:
            raise FormatError(
                {
                    "role": "user",
                    "content": f'Invalid action ({str(exc)[:160]}). Return EXACTLY ONE valid JSON object. Do not batch tools or files. Stop immediately after its closing brace and wait for the observation. Use normal JSON escaping (newline as backslash-n, quote as backslash-quote), not double escaping. Choose a single tool, or {{"answer":"your reply"}}.',
                }
            ) from None
        return {"role": "assistant", "content": content, "extra": {"actions": [action]}}


def run_chat_agent(
    settings, sandbox, project, messages, mode, trajectory_path, event, abort, *, transport=None
):
    model = ChatModel(settings, abort=abort, event=event, transport=transport)
    agent = DefaultAgent(
        model,
        ChatEnvironment(sandbox, mode, event),
        system_template=CHAT_SYSTEM,
        instance_template="{{ task }}",
        step_limit=settings.step_limit,
        wall_time_limit_seconds=settings.task_timeout,
        cost_limit=0,
        output_path=trajectory_path,
    )
    result = agent.run(conversation_prompt(project, messages, mode))
    return {
        **result,
        "reply": result.get("submission", ""),
        "api_calls": len(model.calls),
        "total_tokens": model.total_tokens,
        "provider_calls": model.calls,
    }
