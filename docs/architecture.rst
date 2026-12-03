Architecture
============

PyJabber runs in a single ``asyncio`` event loop (uvloop, or winloop on Windows,
when started from the command line).

Connections
-----------

``Server.run_server`` opens two listeners, both served by
:class:`~pyjabber.network.protocols.XMLProtocol.XMLProtocol`:

* port 5222 (``client_port``), for clients (``jabber:client``);
* port 5269 (``server_port``), for the streams opened by other servers
  (``jabber:server``).

The streams this server opens to other servers are created by the
``ServerConnectionWorker`` (``pyjabber/queues/workers``), which finds the remote
server (``s2s_resolver``: static routes, DNS SRV records, or the domain itself) and
connects with ``XMLProtocolServerOutgoing``.

Every connection is registered in the ``ConnectionManager`` (a singleton), which
knows the bound resources of the users and the streams from and to other servers.

From bytes to stanzas
---------------------

Each connection has its own pipeline:

1. A SAX parser (``pyjabber/network/parsers``) turns the bytes into the stream
   header and its top-level elements.
2. The ``QueueBridge`` passes them, in order, to the *stream negotiator* until the
   stream is ready: STARTTLS, SASL and resource binding for clients
   (``StreamNegotiator``), and STARTTLS with SASL EXTERNAL or Server Dialback for
   servers (``ServerIncomingStreamNegotiator`` and ``ServerStreamNegotiator``).
3. Then they go to the *stanza handler*, which routes messages, presences and IQs:
   to local users, to remote servers (``pyjabber/stream/server``), or to the
   plugin of the IQ namespace.

Features and plugins
--------------------

* ``pyjabber/features``: what is part of the core protocol (RFC 6120 and
  RFC 6121): SASL, presence and its subscriptions.
* ``pyjabber/plugins``: the roster and the XEPs (``xep_XXXX`` packages), loaded
  by the ``PluginManager`` from the ``plugins`` of the parameters.

Stanzas for remote domains wait in the queues of ``pyjabber/queues`` while the
stream to their server is negotiated, and are returned to their senders if it
fails.

Storage
-------

Users, rosters, pending subscriptions, offline messages and PubSub nodes are kept in
SQLite (a file, or in memory) through the async engine of SQLAlchemy
(``pyjabber/db``). The schema is migrated with Alembic on start.
