"""Bounded local configuration; credentials never enter the execution container."""

import os
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv


@dataclass
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(".data").resolve())
    image: str = "sandboxcoder-python:local"
    model: str = "deepseek-flash"
    base_url: str = "https://api.deepseek.com/v1"
    api_key: str = field(default="", repr=False)
    task_timeout: int = 180
    command_timeout: int = 20
    step_limit: int = 15
    token_limit: int = 12000
    output_limit: int = 32000
    chat_timeout: int = 600
    chat_step_limit: int = 40
    chat_token_limit: int = 150000

    def __post_init__(self):
        self.data_dir = Path(self.data_dir).resolve()
        for key in (
            "task_timeout",
            "command_timeout",
            "step_limit",
            "token_limit",
            "output_limit",
            "chat_timeout",
            "chat_step_limit",
            "chat_token_limit",
        ):
            if not 0 < getattr(self, key) <= 1000000:
                raise ValueError(f"Invalid {key}")
        self.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

    @property
    def db_path(self):
        return self.data_dir / "state.sqlite"

    @property
    def owner(self):
        path = self.data_dir / "installation-id"
        if not path.exists():
            tmp = self.data_dir / (".identity-" + uuid4().hex)
            tmp.write_text(uuid4().hex)
            try:
                os.link(tmp, path)
            except FileExistsError:
                pass
            finally:
                tmp.unlink()
        return path.read_text().strip()

    @classmethod
    def from_env(cls):
        load_dotenv(override=False)
        prefix = "SANDBOXCODER_"
        values = {}
        for key in ("data_dir", "image", "model", "base_url", "api_key"):
            value = os.getenv(prefix + key.upper())
            if value:
                values[key] = value
        for key in (
            "task_timeout",
            "command_timeout",
            "step_limit",
            "token_limit",
            "chat_timeout",
            "chat_step_limit",
            "chat_token_limit",
        ):
            if value := os.getenv(prefix + key.upper()):
                values[key] = int(value)
        return cls(**values)
