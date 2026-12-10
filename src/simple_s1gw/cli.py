"""Command line entry point."""

from __future__ import annotations

import argparse
import os
import sys

from .config import ConfigError, load_config, load_env_file
from .gateway import build_server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="simple-s1gw", description="A small System One gateway.")
    parser.add_argument("--config", required=True, help="path to the TOML config")
    parser.add_argument("--env-file", default=os.environ.get("SIMPLE_S1GW_ENV_FILE"), help="env file with judge keys")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8012)
    args = parser.parse_args(argv)
    try:
        env = load_env_file(args.env_file)
        config = load_config(args.config, env)
    except ConfigError as error:
        print(f"simple-s1gw: {error}", file=sys.stderr)
        return 2
    server = build_server(config, args.host, args.port)
    print(f"simple-s1gw listening on http://{args.host}:{args.port} ({len(config.judges)} judges)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
