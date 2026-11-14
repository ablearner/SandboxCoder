"""mini-SWE-agent adapters: model on control host, commands only in owned sandbox."""

import asyncio
import json
import os
import time
from urllib.parse import urlsplit

import httpx

os.environ.setdefault("MSWEA_SILENT_STARTUP", "1")
from minisweagent.agents.default import DefaultAgent
from minisweagent.exceptions import FormatError, Submitted

from sandboxcoder.runtime import Cancelled

SYSTEM = """You are a Python coding agent working in an isolated /workspace directory.
Fix source.py to satisfy the task. Read source.py and test_public.py first. Only modify
source.py; leave tests unchanged. Use standard library only. No network access is available.
Run public tests with: python -m unittest discover -s /workspace -p 'test_public.py' -v
Each command is a fresh bash process with cwd /workspace. Persistent files are shared.
Return exactly one JSON object per turn: {"command":"one bash command"} to execute,
or {"done":true} after writing the fix and running tests. No markdown fences.
Do not just describe a fix: actually edit source.py. End the source file with a newline.
The controller will independently verify your patch in a new container."""


class RemoteModel:
    max_output_tokens = 2048

    def __init__(self, settings, abort=None, event=None, transport=None):
        self.settings = settings
        self.abort = abort or (lambda: False)
        self.event = event or (lambda *a: None)
        self.transport = transport
        self.calls = []
        self.total_tokens = 0

    def prepare_payload(self, payload):
        return payload

    def response_content(self, data):
        return data["choices"][0]["message"]["content"]

    async def _request(self, messages):
        if self.abort():
            raise Cancelled("Task interrupted before model request")
        if not self.settings.api_key:
            raise RuntimeError("model_key_missing")
        if self.total_tokens >= self.settings.token_limit:
            raise RuntimeError("model_token_budget_exceeded")
        payload = {
            "model": self.settings.model,
            "messages": [
                {"role": m["role"], "content": m["content"]}
                for m in messages
                if m["role"] in ("system", "user", "assistant")
            ],
            "response_format": {"type": "json_object"},
            "max_tokens": min(
                self.max_output_tokens, self.settings.token_limit - self.total_tokens
            ),
            "temperature": 0.1,
        }
        payload = self.prepare_payload(payload)
        if len(json.dumps(payload)) > 200000:
            raise RuntimeError("model_context_limit_exceeded")
        started = time.monotonic()
        row = {
            "model": self.settings.model,
            "host": urlsplit(self.settings.base_url).hostname,
            "status": None,
        }
        try:
            async with httpx.AsyncClient(
                timeout=45, transport=self.transport, trust_env=False
            ) as client:
                pending = asyncio.create_task(
                    client.post(
                        self.settings.base_url.rstrip("/") + "/chat/completions",
                        headers={"Authorization": "Bearer " + self.settings.api_key},
                        json=payload,
                    )
                )
                try:
                    while not pending.done():
                        await asyncio.wait({pending}, timeout=0.1)
                        if self.abort():
                            raise Cancelled("Task interrupted during model request")
                    response = await pending
                finally:
                    if not pending.done():
                        pending.cancel()
                        await asyncio.gather(pending, return_exceptions=True)
            row["status"] = response.status_code
            if response.status_code != 200:
                raise RuntimeError(f"model_http_{response.status_code}")
            data = response.json()
            row["usage"] = data.get("usage", {})
            self.total_tokens += row["usage"].get("total_tokens", 0)
            if self.total_tokens > self.settings.token_limit:
                raise RuntimeError("model_token_budget_exceeded")
            return self.response_content(data)
        finally:
            row["seconds"] = round(time.monotonic() - started, 3)
            self.calls.append(row)
            self.event("model.call", row)

    def query(self, messages):
        content = asyncio.run(self._request(messages))
        try:
            action = json.loads(content)
            if not isinstance(action, dict):
                raise TypeError()
            if action == {"done": True}:
                pass
            elif set(action) == {"command"} and isinstance(action["command"], str):
                if not action["command"].strip():
                    raise ValueError()
            else:
                raise ValueError()
        except (TypeError, ValueError):
            raise FormatError(
                {
                    "role": "user",
                    "content": 'Return one JSON object: {"command":"..."} or {"done":true}.',
                }
            ) from None
        return {"role": "assistant", "content": content, "extra": {"actions": [action]}}

    def format_message(self, **kwargs):
        return kwargs

    def format_observation_messages(self, message, outputs, template_vars=None):
        return [
            {"role": "user", "content": json.dumps(output, ensure_ascii=False)}
            for output in outputs
        ]

    def get_template_vars(self):
        return {}

    def serialize(self):
        return {
            "provider": {
                "model": self.settings.model,
                "calls": self.calls,
                "total_tokens": self.total_tokens,
            }
        }


class DockerEnvironment:
    def __init__(self, sandbox, event):
        self.sandbox, self.event = sandbox, event

    def execute(self, action, cwd=""):
        if action.get("done") is True:
            raise Submitted(
                {
                    "role": "exit",
                    "content": "Submitted",
                    "extra": {"exit_status": "Submitted", "submission": "source.py"},
                }
            )
        command = action["command"]
        self.event("command.started", {"command": command})
        result = self.sandbox.run(command)
        self.event("command.finished", result)
        return result

    def get_template_vars(self):
        return {}

    def serialize(self):
        return {"environment": {"kind": "owned_docker", "cwd": "/workspace"}}


def run_agent(settings, sandbox, prompt, trajectory_path, event, abort, *, transport=None):
    model = RemoteModel(settings, abort=abort, event=event, transport=transport)
    agent = DefaultAgent(
        model,
        DockerEnvironment(sandbox, event),
        system_template=SYSTEM,
        instance_template="{{ task }}",
        step_limit=settings.step_limit,
        wall_time_limit_seconds=settings.task_timeout,
        cost_limit=0,
        output_path=trajectory_path,
    )
    result = agent.run(prompt)
    return {
        **result,
        "api_calls": len(model.calls),
        "total_tokens": model.total_tokens,
        "provider_calls": model.calls,
    }
