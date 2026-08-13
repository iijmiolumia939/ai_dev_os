from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from ai_dev_os.graph_poc.runner import GraphPocRunner, JsonFileStore
from ai_dev_os.graph_poc.server import serve


def default_state_dir() -> Path:
    configured_root = os.environ.get("AI_DEV_OS_STATE_ROOT")
    root = Path(configured_root).expanduser() if configured_root else Path.home() / ".ai-dev-os"
    return root / "graph-poc"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Observable three-node development graph PoC")
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=default_state_dir(),
        help="Local persistent state directory",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="Run the bounded repository health job")
    run.add_argument("--repository", type=Path, default=Path.cwd())
    dashboard = commands.add_parser("serve", help="Serve the local live dashboard")
    dashboard.add_argument("--host", default="127.0.0.1")
    dashboard.add_argument("--port", type=int, default=8765)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    store = JsonFileStore(args.state_dir)
    if args.command == "serve":
        serve(store, args.host, args.port)
        return 0
    result = GraphPocRunner(args.repository, store).run()
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
