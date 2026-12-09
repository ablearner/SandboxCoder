"""Pi Coding Agent adapter for the fixed Python repair benchmarks."""

from sandboxcoder.pi_bridge import run_pi, tool_schema

SYSTEM = """You are a Python coding agent working in an isolated /workspace directory.
Fix source.py to satisfy the task. Read source.py and test_public.py first. Only modify
source.py; leave tests unchanged. Use standard library only. No network access is available.
Run public tests with: python -m unittest discover -s /workspace -p 'test_public.py' -v
Each shell command starts in /workspace. Files persist during the task.
Use the shell tool to inspect and edit source.py and run tests. Actually apply the fix.
When finished, reply with a concise summary. The controller independently verifies the
candidate source in a new container. Do not claim tests passed unless their output proves it.
"""


def run_agent(settings, sandbox, prompt, trajectory_path, event, abort):
    def execute(action):
        command = action.get("command")
        if not isinstance(command, str) or not command.strip() or len(command) > 16000:
            return {"error": "Command must be 1..16000 characters"}
        event("command.started", {"command": command})
        result = sandbox.run(command)
        event("command.finished", result)
        return result

    return run_pi(
        settings,
        prompt,
        SYSTEM,
        [tool_schema("shell", {"command": "string"}, ["command"])],
        execute,
        trajectory_path,
        event,
        abort,
    )
