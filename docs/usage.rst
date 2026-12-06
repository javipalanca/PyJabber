=====
Usage
=====


From the command line
---------------------

Once PyJabber is installed (see :doc:`/installation`), ``pyjabber`` starts a server
with the default parameters:

.. code-block:: console

    $ pyjabber

.. code-block:: text

    INFO: Certificates in ~/.local/share/pyjabber/certs (clients that check the certificate of the server must trust ca_cert.pem)
    INFO: Starting protocols...
    INFO: Serving admin webpage on http://localhost:9090
    INFO: Client domain => localhost
    INFO: Server is listening clients on [('127.0.0.1', 5222)]
    INFO: Server is listening servers on [('127.0.0.1', 5269)]
    SUCCESS: Server started...

The options:

.. code-block:: text

    Usage: pyjabber [OPTIONS]

    Options:
      --host TEXT                     Host name  [default: localhost]
      --client_port INTEGER           Server-to-client port  [default: 5222]
      --server_port INTEGER           Server-to-protocols port  [default: 5269]
      --family [ipv4|ipv6]            (ipv4 / ipv6)  [default: ipv4]
      --timeout INTEGER               Timeout for connection  [default: 60]
      --database_path TEXT            Path for db file  [default:
                                      ./pyjabber.db]
      --database_purge                Restore db file to default state (empty)
      --database_in_memory            Database in memory. The data will be erased
                                      after protocols shutdown
      --message_persistence           Keep the unsent messages in memory waiting
                                      for the receiver client to connect
      --cert_path TEXT                Directory of the local CA and the generated
                                      certificates (default: the pyjabber data
                                      directory of the user, or $PYJABBER_HOME)
      --cert FILE                     Certificate of the host (PEM, with its
                                      chain), e.g. from a public CA. Needs --key;
                                      no certificate is generated then
      --key FILE                      Private key (PEM) of the certificate given
                                      with --cert
      --s2s_route DOMAIN=ADDRESS[:PORT]
                                      Where to connect to reach a remote domain
                                      (S2S). Without a route, the SRV records of
                                      the domain (_xmpp-server._tcp) are used, or
                                      else the domain itself, port 5269. Repeat it
                                      for several
      --s2s_trusted_ca FILE           CA file (PEM) trusted to authenticate remote
                                      servers, besides the system CAs. Repeat it
                                      for several CAs
      --s2s_dialback                  Accept and use Server Dialback (XEP-0220) to
                                      authenticate remote servers whose
                                      certificate cannot authenticate them (e.g.
                                      Let's Encrypt certificates without
                                      clientAuth). Weaker: it relies on the DNS
      -v, --verbose                   Show verbose debug level: -v INFO -vv DEBUG,
                                      -vvv level TRACE,
      --log_path TEXT                 Path to log dumpfile
      -D, --debug                     Enables debug mode in Asyncio
      -f, --force                     Runs without waiting confirmation
      --help                          Show this message and exit.

For example, a server for the domain ``example.com``, with its database in
``/var/lib/pyjabber`` and debug logs:

.. code-block:: console

    $ pyjabber --host example.com --database_path /var/lib/pyjabber/pyjabber.db -vv


From Python
-----------

:class:`~pyjabber.server.Server` takes its configuration in a
:class:`~pyjabber.server_parameters.Parameters` object, and ``Server.start()`` is a
coroutine:

.. code-block:: python

    import asyncio

    from pyjabber import Parameters, Server

    server = Server(Parameters(host="example.com", database_in_memory=True))
    asyncio.run(server.start())

As a coroutine, the server can run together with other tasks of an asyncio
application:

.. code-block:: python

    async def main():
        server = Server(Parameters(host="example.com"))
        await asyncio.gather(server.start(), my_other_task())

    asyncio.run(main())

``server.ready`` is an :class:`asyncio.Event` set when the server is listening.


Parameters
----------

.. list-table::
   :widths: 25 20 55
   :header-rows: 1

   * - Parameter
     - Default
     - Description
   * - ``host``
     - ``"localhost"``
     - Domain of the server (CLI: ``--host``)
   * - ``client_port``
     - ``5222``
     - Port for client connections (``--client_port``)
   * - ``server_port``
     - ``5269``
     - Port for server-to-server connections (``--server_port``)
   * - ``family``
     - ``socket.AF_INET``
     - IPv4 or IPv6 (``--family``)
   * - ``bind_addresses``
     - host name and local IP
     - Addresses the listeners are bound to
   * - ``connection_timeout``
     - ``60``
     - Seconds without traffic before a connection is closed (``--timeout``)
   * - ``database_path``
     - ``./pyjabber.db``
     - SQLite database file (``--database_path``)
   * - ``database_in_memory``
     - ``False``
     - Database in memory, lost when the server stops (``--database_in_memory``)
   * - ``database_purge``
     - ``False``
     - Empty the database on start (``--database_purge``)
   * - ``message_persistence``
     - ``True``
     - Keep the messages for offline users until they log in. From the command
       line it is off unless ``--message_persistence`` is given
   * - ``cert_path``
     - user data directory
     - Directory of the local CA and the generated certificates (``--cert_path``,
       see :doc:`/federation`)
   * - ``cert_file``, ``key_file``
     - ``None``
     - Your own certificate (PEM, with its chain) and its key, instead of a
       generated one (``--cert``, ``--key``)
   * - ``s2s_trusted_cas``
     - ``[]``
     - CA files trusted to authenticate remote servers, besides the system CAs
       (``--s2s_trusted_ca``, repeatable)
   * - ``s2s_routes``
     - ``{}``
     - Address and port of remote domains, ``{domain: (address, port)}``
       (``--s2s_route DOMAIN=ADDRESS[:PORT]``, repeatable)
   * - ``s2s_dialback``
     - ``False``
     - Accept and use Server Dialback (XEP-0220) for remote servers
       (``--s2s_dialback``)
   * - ``verbose``
     - ``False``
     - Log the XML of every connection
   * - ``plugins``
     - all
     - Namespaces of the plugins (XEPs) enabled
   * - ``items``
     - PubSub and HTTP Upload
     - Services announced with Service Discovery (XEP-0030)


Client startup protection
-------------------------

Incoming client connections share a per-server negotiation gate. Established
sessions release their slots; server-to-server connections do not use this gate.
The defaults are 100 concurrent negotiations, 1024 combined active and queued
negotiations, and a 60-second deadline covering both queueing and negotiation.
Excess or expired negotiations are closed and logged.

Configure these settings when constructing the server::

    server = Server(Parameters(
        max_concurrent_negotiations=100,
        max_pending_negotiations=1024,
        negotiation_timeout=60,
        fd_limit_target=16384,
    ))

Explicit fields override environment variables. Omitted fields read the
environment once when Parameters is constructed:

.. list-table:: Startup settings
   :header-rows: 1

   * - Parameters field
     - Environment variable
     - CLI option
   * - max_concurrent_negotiations
     - PYJABBER_NEGOTIATION_CONCURRENCY
     - --negotiation_concurrency
   * - max_pending_negotiations
     - PYJABBER_NEGOTIATION_CAPACITY
     - --negotiation_capacity
   * - negotiation_timeout
     - PYJABBER_NEGOTIATION_TIMEOUT
     - --negotiation_timeout
   * - fd_limit_target
     - PYJABBER_FD_LIMIT_TARGET
     - --fd_limit_target

Concurrency and capacity must be positive integers, with capacity at least as
large as concurrency. The timeout must be finite and positive. The existing
connection_timeout setting controls inactivity separately.

On Unix, the server attempts to raise the process soft FD limit to 16384 before
creating workers and listeners. An existing higher limit is preserved and the
hard limit is never changed. If the OS refuses, the effective limit is logged.
Set fd_limit_target=None in Python, or 0 in any interface, to disable adjustment.
Native Windows has no RLIMIT_NOFILE: FD adjustment is skipped, but the gate is
still used. This does not imply unlimited sockets on Windows.

These are startup protections, not a promise of unlimited established sessions.
Each client still needs its own socket and memory; OS limits and available
resources determine the maximum sustainable number of sessions. Client-side
startup admission (for example in SPADE) reduces unnecessary server queueing.
The server settings also apply when launched through ``spade run`` via the
PYJABBER_* variables, or via ``xmpp_server_options`` for an embedded server.
