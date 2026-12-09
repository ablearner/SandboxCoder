"""Conversation context and Pi tools backed by the existing Docker execution layer."""

import json

from sandboxcoder.docker_operations import DockerOperations
from sandboxcoder.pi_bridge import run_pi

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
choose the next action. Return a natural-language final response when finished or when you need clarification. Do not describe tool calls as text. Reply in the user's language.
In PLAN mode only ls, read, find and grep are permitted; propose changes without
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


def run_chat_agent(settings, sandbox, project, messages, mode, trajectory_path, event, abort):
    environment = DockerOperations(sandbox, mode, event)
    return run_pi(
        settings,
        conversation_prompt(project, messages, mode),
        CHAT_SYSTEM,
        [],
        environment.execute,
        trajectory_path,
        event,
        abort,
        native_mode=mode,
    )
