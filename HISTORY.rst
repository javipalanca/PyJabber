=======
History
=======
Unreleased
----------
* Connections still open when the program ends no longer print
  ``RuntimeError: Event loop is closed`` and ``Task was destroyed but it is pending!``
  at exit: the inactivity timer of a stream is cancelled safely after the loop is
  closed.
* The inactivity timer is a ``call_later`` handle: receiving data no longer creates and
  cancels an asyncio task for every chunk.

0.5.2 (2026-12-07)
------------------
* Bound concurrent client negotiations (100), total active/queued negotiations
  (1024), and their combined queue/handshake deadline (60 seconds), configurable
  through Parameters, CLI options, and environment variables.
* Automatically request a 16384 soft FD limit on Unix without changing the hard
  limit; configurable or disabled with PYJABBER_FD_LIMIT_TARGET.
* Remove abruptly disconnected clients from the connection registry and close
  rejected or failed negotiations without leaving stale sessions.
* Ignore presence cleanup for clients that disconnect after authentication but
  before binding a resource, preserving any other sessions of the same user.

0.5.1 (2026-12-05)
------------------
* PubSub (XEP-0060): create and configure a node in one request (``<create/>`` with
  ``<configure/>``, §8.1.3); it was rejected as two operations. The configuration is
  not applied yet (same as before).

0.5.0 (2026-12-03)
------------------
First release of the asyncio rewrite (0.4.6b1 was a preview of it), with
server-to-server federation:

* Presence, roster and PubSub rewritten on asyncio and the async SQLAlchemy engine.
* Message routing: messages to a bare JID go to the available resources with the
  highest non-negative priority (RFC 6121 §8.5.2.1); bare JID lookups no longer match
  other users with the same prefix; messages from remote servers are delivered.
* Offline messages (``--message_persistence``) are delivered after the initial
  presence, in order (XEP-0160); before, it depended on a race.
* Presence: available/unavailable broadcast to subscribers, initial presence with the
  contacts' presence, unavailable when a client disconnects, subscription approval
  followed by the contact's presence, requests to offline users kept until they log
  in, unsubscribe/unsubscribed forwarded to the contact.
* Roster: removing contacts works, server-managed ``subscription``/``ask`` cannot be
  changed by clients, roster pushes to the user's resources.
* PubSub (XEP-0060): storage kept in sync with the database (UPDATE/DELETE without
  WHERE, missing commits), several subscribers per node, retract, purge, owner
  subscriptions, notifications; errors answered instead of swallowed.
* The server stamps ``from`` on messages (a client could impersonate other users).
* IQ errors from plugins are sent inside ``<iq type='error'/>``.
* Data after a client's ``</stream:stream>`` is ignored; protocol violations answered
  with ``<not-well-formed/>`` (same as the hotfix to master).
* ``--database_purge`` now purges the database.
* SASL, ping, stream errors, S2S workers and connection manager fixes.
* Test suite updated to the async code.
* Supported Python versions: 3.10 to 3.14. Python 3.9 (end of life) is no longer
  supported; Python 3.15 is tested in CI as experimental.
* README rewritten (description, quick start, features and XEPs as they are now).
  The project lives at https://github.com/javipalanca/PyJabber.
* The documentation is published on GitHub Pages
  (https://javipalanca.github.io/PyJabber/) with every release tag, and built
  (warnings as errors) on every pull request. Read the Docs had been failing to
  build it since May 2026. Usage, installation, architecture and control panel
  pages updated; the stale generated API pages removed.
* The Makefile and CONTRIBUTING use uv, ruff and the current release process.
* Releases are published to PyPI with Trusted Publishing (no token), after
  checking that the tag matches the version of the package.
* Server-to-server federation (RFC 6120 §13): STARTTLS with certificate checks on both
  ends and SASL EXTERNAL (XEP-0178) with the generated certificates. Messages, IQs
  (ping, requests to full JIDs and their answers) and presences (subscriptions,
  broadcast, probes, directed presence) are routed between servers. Stanzas wait for
  the stream to be negotiated and are returned to their senders if it fails.
  ``Parameters.s2s_routes`` sets the address of remote domains (default: the domain,
  port 5269); ``Parameters.bind_addresses`` the addresses the server listens on.
* The upload service (XEP-0363) no longer breaks the IQs of servers without it.
* STARTTLS: the stream header sent right after the TLS handshake was sometimes
  dropped, and the connection hung.
* ``test/s2s`` and ``test/e2e`` run again; the end-to-end tests start the servers in
  subprocesses (two federated domains for S2S).
* **Security**: versions <= 0.4.x shipped a CA together with its private key (in the
  repository and in the package), so anyone could sign certificates trusted by any
  pyjabber server. It is no longer shipped: each installation generates its own CA
  in the cert path on the first start, and a cert path that still holds the published
  CA gets a new one (and new host certificates). Clients that trusted the old CA must
  trust the new local one (``ca_cert.pem`` in the cert path).
* S2S trusts only the system CAs and the ones given with
  ``Parameters.s2s_trusted_cas`` / ``--s2s_trusted_ca`` (never the local CA by
  itself, and never the published one: the server refuses to start). To federate
  servers with private certificates, sign them with one CA and trust it in all.
* Generated certificates carry SubjectKeyIdentifier/AuthorityKeyIdentifier and
  extended key usages for TLS server and client (Python 3.13 strict checks), and
  their private keys are written readable only by their owner.
* The certificates are kept in the data directory of the user
  (``~/.local/share/pyjabber/certs`` on Linux, ``~/Library/Application
  Support/pyjabber/certs`` on macOS, ``%LOCALAPPDATA%\pyjabber\certs`` on Windows;
  ``$PYJABBER_HOME/certs`` if set) instead of inside the installed package. The
  server logs where they are.
* Own certificates: ``--cert``/``--key`` (``Parameters.cert_file``/``key_file``),
  e.g. from a public CA. The server warns if the certificate does not cover the
  host, has expired or lacks the ``clientAuth`` usage that federation needs (the
  certificates of Let's Encrypt lack it since 2026).
* ``--s2s_route DOMAIN=ADDRESS[:PORT]`` sets static S2S routes from the command line.
* New documentation page: Certificates and federation.
* Remote domains are found through their DNS SRV records (``_xmpp-server._tcp``,
  RFC 6120 §3.2), tried by priority and weight, before the fallback to the domain
  itself on port 5269. New dependency: ``dnspython``.
* Each remote domain is connected in a task of its own, with a connection timeout:
  a slow or unreachable server no longer delays the connections to the others.
* Server Dialback (XEP-0220, keys of XEP-0185), disabled by default:
  ``--s2s_dialback`` (``Parameters.s2s_dialback``). It federates servers whose
  certificate cannot authenticate them as TLS clients (e.g. Let's Encrypt
  certificates without ``clientAuth``), checking the key of the remote server with
  the authoritative server of its domain. With it, incoming S2S connections no
  longer request the certificate of the remote server, and the server only
  presents its own in the connections it opens if it has ``clientAuth``.

0.1.10 (2025-12-28)
-------------------
* Changed default database path. Now, it will create a *Pyjabber.db* file in the working dir where the server is launched
* Fixed, refactored and sped up the STARTTLS process. Now there's an independent worker (async task), who awaits from a queue for TLS upgrades petitions from StreamHandler objects.

0.1.9.post1 (2024-12-18)
------------------------
* Update the README + HISTORY

0.1.9 (2024-12-17)
------------------
* Added Uvloop for unix-like os (improved loop event, compared to default asyncio loop)
* Fixed Windows bug with Ctrl+C and not being able to stop the server.
* Changed the async treatment of the server. Now the function start() returns a coroutine, and must be launched from ``asyncio.run()`` or similar

0.1.8 (2024-12-03)
------------------
* Fix previous release

0.1.7 (2024-12-03)
------------------

* Added Pubsub XEP (Service discovery, create node, delete node, publish, subscribe and retrieve subs)
* Added Service Discovery XEP
* Added Dataforms XEP
* Added --database_purge flag to reset database (erase any register)
* Refact singleton scheme
* Refact XEP scheme (migration to singleton)
* Create shared variables via contextvars
* Different refacts to the code

0.1.6 (2024-07-15)
------------------
* Updated depenencies version


0.1.5 (2024-08-12)
------------------
* Fixed minor bugs


0.1.4 (2024-07-15)
------------------
* Fixed minor bugs

0.1.3 (2024-07-12)
------------------
* Fixed bugs related to TLS (STARTTLS). Now, the constructor/CLI has a new boolean argument (*enable_tls1_3*). By default, the server will now accept up to TLSv1.2 to avoid some incompatibility found with legacy XMPP clients.
* Finished presence subscription for local bound (presence client within the same server)
* S2S available now (Creating and receiving connection from remote XMPP servers)
* Now it's possible to pass custom certificate via the constructor/CLI argument (path to the file). It will asume the names as {*name*}_cert.pem and {*name*}_key.pem
* Embedded script to create certificate bound with the hostname of the machine (*hostname*.local).
* Added unit test to the project (Thanks to @sosanzma)

0.1.2 (2024-05-31)
------------------

* Fixed minor bugs

0.1.1 (2024-05-30)
------------------

* First release on PyPI.
