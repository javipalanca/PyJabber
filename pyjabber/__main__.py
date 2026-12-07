import logging
import os
import socket
import sys
from typing import Dict, Tuple

import click
import yaml

from pyjabber.server_parameters import Parameters

if sys.platform != "win32":
    from uvloop import run
else:
    from winloop import run

from loguru import logger

from pyjabber.server import Server

FILE_PATH = os.path.dirname(os.path.abspath(__file__))
DEFAULT_S2S_PORT = 5269


def parse_s2s_route(value: str) -> Tuple[str, Tuple[str, int]]:
    """``domain=address[:port]`` (``[address]:port`` for IPv6) -> (domain, (a, p))"""
    domain, sep, target = value.partition("=")
    domain, target = domain.strip(), target.strip()
    if not sep or not domain or not target:
        raise ValueError(f"expected DOMAIN=ADDRESS[:PORT], got {value!r}")

    if target.startswith("["):  # [IPv6]:port
        address, _, rest = target[1:].partition("]")
        port = rest[1:] if rest.startswith(":") else ""
        if rest and not rest.startswith(":"):
            raise ValueError(f"invalid address in {value!r}")
    elif target.count(":") == 1:
        address, port = target.split(":")
    else:  # a name, an IPv4 address or a bare IPv6 address
        address, port = target, ""

    if not address:
        raise ValueError(f"missing address in {value!r}")
    try:
        port_number = int(port) if port else DEFAULT_S2S_PORT
    except ValueError:
        raise ValueError(f"invalid port in {value!r}") from None
    if not 0 < port_number < 65536:
        raise ValueError(f"invalid port in {value!r}")
    return domain, (address, port_number)


def _s2s_routes_option(ctx, param, values) -> Dict[str, Tuple[str, int]]:
    try:
        return dict(parse_s2s_route(value) for value in values)
    except ValueError as e:
        raise click.BadParameter(str(e)) from None


class InterceptHandler(logging.Handler):
    """
    Redirects all logging from stdlib to loguru
    """

    def emit(self, record):
        try:
            lvl = logger.level(record.levelname).name
        except ValueError:
            lvl = record.levelno

        frame, depth = logging.currentframe(), 2
        while frame and frame.f_code.co_filename == logging.__file__:
            frame = frame.f_back
            depth += 1

        logger.opt(depth=depth, exception=record.exc_info).log(lvl, record.getMessage())


def load_config(path=os.path.join(FILE_PATH, "config/config.yaml")):
    try:
        with open(path, "r") as f:
            raw_config = yaml.safe_load(f) or {}

        flat_config = {}

        for section in ["connection", "db", "logs"]:
            if section in raw_config and raw_config[section]:
                flat_config.update(raw_config[section])

        for section in ["modules", "items"]:
            if section in raw_config and raw_config[section]:
                flat_config[section] = raw_config[section]

        if "flags" in raw_config and raw_config["flags"]:
            for flag in raw_config["flags"]:
                flat_config[flag] = True

        return flat_config
    except FileNotFoundError:
        return {}


config_defaults = load_config()


@click.command(
    context_settings=dict(default_map=config_defaults, auto_envvar_prefix="PYJABBER")
)
@click.option(
    "--host", type=str, default="localhost", show_default=True, help="Host name"
)
@click.option(
    "--client_port",
    type=int,
    default=5222,
    show_default=True,
    help="Server-to-client port",
)
@click.option(
    "--server_port",
    type=int,
    default=5269,
    show_default=True,
    help="Server-to-protocols port",
)
@click.option(
    "--family",
    type=click.Choice(["ipv4", "ipv6"], case_sensitive=False),
    default="ipv4",
    show_default=True,
    help="(ipv4 / ipv6)",
)
@click.option(
    "--timeout", type=int, default=60, show_default=True, help="Timeout for connection"
)
@click.option(
    "--database_path",
    type=str,
    default=os.path.join(os.getcwd(), "pyjabber.db"),
    show_default=True,
    help="Path for db file",
)
@click.option(
    "--database_purge",
    is_flag=True,
    help="Restore db file to default state (empty)",
)
@click.option(
    "--database_in_memory",
    is_flag=True,
    help="Database in memory. The data will be erased after protocols shutdown",
)
@click.option(
    "--message_persistence",
    is_flag=True,
    help=(
        "Keep the unsent messages in memory waiting for the receiver client to connect"
    ),
)
@click.option(
    "--cert_path",
    type=str,
    default=None,
    help=(
        "Directory of the local CA and the generated certificates (default: "
        "the pyjabber data directory of the user, or $PYJABBER_HOME)"
    ),
)
@click.option(
    "--cert",
    "cert_file",
    type=click.Path(exists=True, dir_okay=False),
    help=(
        "Certificate of the host (PEM, with its chain), e.g. from a public CA. "
        "Needs --key; no certificate is generated then"
    ),
)
@click.option(
    "--key",
    "key_file",
    type=click.Path(exists=True, dir_okay=False),
    help="Private key (PEM) of the certificate given with --cert",
)
@click.option(
    "--s2s_route",
    "s2s_routes",
    multiple=True,
    callback=_s2s_routes_option,
    metavar="DOMAIN=ADDRESS[:PORT]",
    help=(
        "Where to connect to reach a remote domain (S2S). Without a route, the "
        "SRV records of the domain (_xmpp-server._tcp) are used, or else the "
        "domain itself, port 5269. Repeat it for several"
    ),
)
@click.option(
    "--s2s_trusted_ca",
    "s2s_trusted_cas",
    type=click.Path(exists=True, dir_okay=False),
    multiple=True,
    help=(
        "CA file (PEM) trusted to authenticate remote servers, besides the system "
        "CAs. Repeat it for several CAs"
    ),
)
@click.option(
    "--s2s_dialback",
    is_flag=True,
    help=(
        "Accept and use Server Dialback (XEP-0220) to authenticate remote servers "
        "whose certificate cannot authenticate them (e.g. Let's Encrypt "
        "certificates without clientAuth). Weaker: it relies on the DNS"
    ),
)
@click.option(
    "-v",
    "--verbose",
    count=True,
    help="Show verbose debug level: -v INFO -vv DEBUG, -vvv level TRACE, ",
)
@click.option(
    "--negotiation_concurrency",
    "max_concurrent_negotiations",
    type=click.IntRange(min=1),
    envvar="PYJABBER_NEGOTIATION_CONCURRENCY",
    help="Concurrent client negotiations (default: 100).",
)
@click.option(
    "--negotiation_capacity",
    "max_pending_negotiations",
    type=click.IntRange(min=1),
    envvar="PYJABBER_NEGOTIATION_CAPACITY",
    help="Active plus queued client negotiations (default: 1024).",
)
@click.option(
    "--negotiation_timeout",
    type=float,
    envvar="PYJABBER_NEGOTIATION_TIMEOUT",
    help="Seconds for queueing plus negotiation (default: 60).",
)
@click.option(
    "--fd_limit_target",
    type=click.IntRange(min=0),
    envvar="PYJABBER_FD_LIMIT_TARGET",
    help="Target soft FD limit; 0 disables adjustment (default: 16384).",
)
@click.option("--log_path", type=str, help="Path to log dumpfile")
@click.option("--debug", "-D", is_flag=True, help="Enables debug mode in Asyncio")
@click.option("--force", "-f", is_flag=True, help="Runs without waiting confirmation")
def main(
    host,
    client_port,
    server_port,
    family,
    timeout,
    database_path,
    database_purge,
    database_in_memory,
    message_persistence,
    cert_path,
    cert_file,
    key_file,
    s2s_routes,
    s2s_trusted_cas,
    s2s_dialback,
    verbose,
    log_path,
    debug,
    force,
    max_concurrent_negotiations,
    max_pending_negotiations,
    negotiation_timeout,
    fd_limit_target,
):
    if database_purge and not force:
        click.confirm(
            "The <database_purge> flag is present. This means that ALL INFORMATION "
            "stored will be DELETED from the db file. This action is irreversible. "
            "Do you want to keep the execution?",
            abort=True,
        )

    logging.basicConfig(handlers=[InterceptHandler()], level=0, force=True)

    logger.remove()

    verbosity = set_verbosity(verbose)

    if log_path:
        log_file = open(os.path.join(log_path, "pyjabber.log"), "w")
        logger.add(
            log_file,
            enqueue=True,
            format="<green>{time}</green> - <level>{level}: {message}</level>",
            level=verbosity,
        )

    logger.add(
        sys.stderr,
        enqueue=True,
        format=(
            "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> - "
            "<level>{level}: {message}</level>"
        ),
        level=verbosity,
    )

    logging.getLogger("sqlalchemy.engine").setLevel(logging.NOTSET)
    logging.getLogger("alembic").setLevel(logging.NOTSET)

    startup_options = {
        "max_concurrent_negotiations": max_concurrent_negotiations,
        "max_pending_negotiations": max_pending_negotiations,
        "negotiation_timeout": negotiation_timeout,
        "fd_limit_target": fd_limit_target,
    }
    param = Parameters(
        **{key: value for key, value in startup_options.items() if value is not None},
        host=host,
        client_port=client_port,
        server_port=server_port,
        family=socket.AF_INET if family == "ipv4" else socket.AF_INET6,
        connection_timeout=timeout,
        database_path=database_path,
        database_purge=database_purge,
        database_in_memory=database_in_memory,
        cert_path=cert_path,
        cert_file=cert_file,
        key_file=key_file,
        s2s_routes=s2s_routes,
        s2s_trusted_cas=list(s2s_trusted_cas),
        s2s_dialback=s2s_dialback,
        message_persistence=message_persistence,
        verbose=verbosity == "TRACE",
        plugins=config_defaults["modules"],
        items=config_defaults["items"],
    )

    server = Server(param)

    run(server.start(), debug=debug)

    return 0


def set_verbosity(verbose):
    if verbose == 1:
        return "INFO"
    elif verbose == 2:
        return "DEBUG"
    elif verbose == 3:
        return "TRACE"
    else:
        return "SUCCESS"


"""Allow cookiecutter to be executable through `python -m pyjabber`."""

if __name__ == "__main__":
    sys.exit(main())  # pragma: no cover
