"""Local service entry points; API and Worker deliberately run as separate processes."""

import argparse
import json
import signal
import sys

from sandboxcoder.config import Settings


def main():
    parser = argparse.ArgumentParser(description="SandboxCoder local operator platform")
    commands = parser.add_subparsers(dest="command", required=True)
    api = commands.add_parser("serve", help="Serve API and UI on loopback")
    api.add_argument("--port", type=int, default=58100)
    commands.add_parser("worker", help="Run the single durable task Worker")
    commands.add_parser("doctor", help="Check Docker and sandbox image (no secrets printed)")
    for name in ("projects", "import", "export", "chat"):
        command = commands.add_parser(name)
        command.add_argument("--url", default="http://127.0.0.1:58100")
        if name == "import":
            command.add_argument("directory")
            command.add_argument("--name")
            command.add_argument("--test-command", default="")
        elif name == "export":
            command.add_argument("project")
            command.add_argument("destination")
        elif name == "chat":
            command.add_argument("--project")
            command.add_argument("--session")
            command.add_argument("--mode", choices=("code", "plan"), default="code")
            command.add_argument("-m", "--message")
    args = parser.parse_args()
    if args.command in {"projects", "import", "export", "chat"}:
        import httpx

        from sandboxcoder.client import run_client

        try:
            run_client(args)
        except (ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
            print(str(exc), file=sys.stderr)
            raise SystemExit(1) from None
        return
    settings = Settings.from_env()
    if args.command == "serve":
        import uvicorn

        from sandboxcoder.api import create_app

        uvicorn.run(create_app(settings), host="127.0.0.1", port=args.port)
    elif args.command == "worker":
        from sandboxcoder.worker import Worker

        with Worker(settings) as worker:
            for name in (signal.SIGINT, signal.SIGTERM):
                signal.signal(name, lambda *_: worker.stop.set())
            worker.serve()
    else:
        from sandboxcoder.runtime import DockerManager

        manager = DockerManager(settings)
        try:
            print(
                json.dumps(
                    {
                        "docker": manager.client.ping(),
                        "image_id": manager.image_id(),
                        "model": settings.model,
                        "key_configured": bool(settings.api_key),
                        "owned_containers": len(manager.owned_containers()),
                    },
                    indent=2,
                )
            )
        finally:
            manager.client.close()


if __name__ == "__main__":
    main()
