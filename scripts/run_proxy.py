#!/usr/bin/env python3
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alpha_backtest_lab.proxy.config import ProxyConfig
from alpha_backtest_lab.proxy.logging_config import setup_logging
from alpha_backtest_lab.proxy.server import create_server


def main() -> None:
    env_cfg = ProxyConfig.from_env()
    logger = setup_logging()
    parser = argparse.ArgumentParser(description="Run the AlphaBacktestLab OpenAI-compatible LLM proxy.")
    parser.add_argument("--db", default=env_cfg.db_path)
    parser.add_argument("--host", default=env_cfg.host)
    parser.add_argument("--port", type=int, default=env_cfg.port)
    parser.add_argument("--mode", choices=["capture", "debug"], default=env_cfg.mode)
    parser.add_argument("--api-key", default=env_cfg.local_api_key)
    parser.add_argument("--require-auth", action="store_true", default=env_cfg.require_auth)
    parser.add_argument("--no-auth", action="store_true", help="Disable local proxy auth for local testing.")
    args = parser.parse_args()

    cfg = ProxyConfig(
        db_path=args.db,
        host=args.host,
        port=args.port,
        mode=args.mode,
        local_api_key=args.api_key,
        require_auth=False if args.no_auth else bool(args.require_auth),
        upstream_api_key=env_cfg.upstream_api_key,
        upstream_api_base=env_cfg.upstream_api_base,
        upstream_model=env_cfg.upstream_model,
        timeout_seconds=env_cfg.timeout_seconds,
        max_body_bytes=env_cfg.max_body_bytes,
        capture_delay_seconds_min=env_cfg.capture_delay_seconds_min,
        capture_delay_seconds_max=env_cfg.capture_delay_seconds_max,
        log_level=env_cfg.log_level,
        log_format=env_cfg.log_format,
        capture_spool_dir=env_cfg.capture_spool_dir,
    )
    server = create_server(cfg)
    logger.info("proxy listening host=%s port=%d mode=%s db=%s", cfg.host, server.server_address[1], cfg.mode, cfg.db_path)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("proxy shutting down (keyboard interrupt)")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
