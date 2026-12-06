"""Command line options that configure the certificates and the S2S routes."""

from unittest.mock import patch

import pytest
from click.testing import CliRunner

from pyjabber.__main__ import main, parse_s2s_route


@pytest.mark.parametrize(
    "value, expected",
    [
        ("b.test=127.0.0.1:5279", ("b.test", ("127.0.0.1", 5279))),
        ("b.test=xmpp.b.test", ("b.test", ("xmpp.b.test", 5269))),
        (" b.test = 10.0.0.2 ", ("b.test", ("10.0.0.2", 5269))),
        ("b.test=[::1]:5279", ("b.test", ("::1", 5279))),
        ("b.test=[::1]", ("b.test", ("::1", 5269))),
        ("b.test=::1", ("b.test", ("::1", 5269))),
    ],
)
def test_parse_s2s_route(value, expected):
    assert parse_s2s_route(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "b.test",
        "=127.0.0.1",
        "b.test=",
        "b.test=127.0.0.1:port",
        "b.test=127.0.0.1:0",
        "b.test=127.0.0.1:70000",
        "b.test=:5269",
        "b.test=[::1]x",
    ],
)
def test_parse_s2s_route_invalid(value):
    with pytest.raises(ValueError):
        parse_s2s_route(value)


def run_cli(*args):
    with (
        patch("pyjabber.__main__.Server") as server,
        patch("pyjabber.__main__.run"),
        patch("pyjabber.__main__.logger"),
        patch("pyjabber.__main__.logging"),
    ):
        result = CliRunner().invoke(main, list(args))
    return result, server


def test_cli_passes_certificates_and_routes(tmp_path):
    cert, key, ca = (tmp_path / n for n in ("cert.pem", "key.pem", "ca.pem"))
    for path in (cert, key, ca):
        path.write_text("-")

    result, server = run_cli(
        "--host",
        "a.test",
        "--cert",
        str(cert),
        "--key",
        str(key),
        "--s2s_trusted_ca",
        str(ca),
        "--s2s_route",
        "b.test=127.0.0.1:5279",
        "--s2s_route",
        "c.test=xmpp.c.test",
    )

    assert result.exit_code == 0, result.output
    (param,) = server.call_args.args
    assert param.cert_file == str(cert)
    assert param.key_file == str(key)
    assert param.s2s_trusted_cas == [str(ca)]
    assert param.s2s_routes == {
        "b.test": ("127.0.0.1", 5279),
        "c.test": ("xmpp.c.test", 5269),
    }


@pytest.mark.parametrize("args, enabled", [([], False), (["--s2s_dialback"], True)])
def test_cli_dialback(args, enabled):
    result, server = run_cli(*args)
    assert result.exit_code == 0, result.output
    assert server.call_args.args[0].s2s_dialback is enabled


def test_cli_rejects_a_bad_route():
    result, server = run_cli("--s2s_route", "b.test")
    assert result.exit_code == 2
    assert "DOMAIN=ADDRESS[:PORT]" in result.output
    server.assert_not_called()


def test_cli_rejects_a_missing_cert(tmp_path):
    result, server = run_cli("--cert", str(tmp_path / "missing.pem"))
    assert result.exit_code == 2
    server.assert_not_called()


def test_cli_startup_limits_override_environment(monkeypatch):
    """CLI arguments override environment settings passed through to Parameters."""
    monkeypatch.setenv("PYJABBER_NEGOTIATION_CONCURRENCY", "10")
    monkeypatch.setenv("PYJABBER_FD_LIMIT_TARGET", "32768")
    result, server = run_cli(
        "--negotiation_concurrency",
        "3",
        "--negotiation_capacity",
        "20",
        "--negotiation_timeout",
        "15",
    )
    assert result.exit_code == 0, result.output
    settings = server.call_args.args[0]
    assert settings.max_concurrent_negotiations == 3
    assert settings.max_pending_negotiations == 20
    assert settings.negotiation_timeout == 15
    assert settings.fd_limit_target == 32768
