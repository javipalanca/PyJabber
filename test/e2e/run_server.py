"""
Runs a pyjabber server in its own process, for the end-to-end tests.

The server keeps its state in module globals (configuration, connections,
presences, database), so two servers cannot share a process: the S2S tests start
one process per domain.

Usage: python run_server.py '<Parameters fields as JSON>'
"""

import asyncio
import json
import sys

from loguru import logger

from pyjabber.server import Server
from pyjabber.server_parameters import Parameters


def main():
    config = json.loads(sys.argv[1])
    config["s2s_routes"] = {
        domain: tuple(route) for domain, route in config.get("s2s_routes", {}).items()
    }

    logger.remove()
    logger.add(sys.stderr, level="DEBUG")

    server = Server(Parameters(**config))
    asyncio.run(server.start())


if __name__ == "__main__":
    main()
