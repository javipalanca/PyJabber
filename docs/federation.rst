=============================
Certificates and federation
=============================

PyJabber encrypts every connection with TLS (STARTTLS). Client connections (C2S)
only need a certificate for the domain of the server. Connections between servers
(S2S, *federation*) also use the certificates to prove which domain each server is.


Where the certificates are
--------------------------

Unless you give your own certificate (see below), on the first start PyJabber
generates in its *cert path*:

* ``ca_cert.pem`` and ``ca_key.pem``: a certificate authority (CA) of its own,
  different in each installation.
* ``<host>_cert.pem`` and ``<host>_key.pem``: the certificate of the domain, signed
  by that CA.

The private keys are written readable only by their owner. The cert path is, by
default, the data directory of the user that runs the server:

======================  ==============================================================
Linux and other Unix    ``$XDG_DATA_HOME/pyjabber/certs`` (``~/.local/share/pyjabber/certs``)
macOS                   ``~/Library/Application Support/pyjabber/certs``
Windows                 ``%LOCALAPPDATA%\pyjabber\certs``
======================  ==============================================================

The environment variable ``PYJABBER_HOME`` replaces that data directory (the
certificates go to ``$PYJABBER_HOME/certs``), and ``--cert_path`` (``cert_path`` in
``Parameters``) sets the cert path itself. The server logs the cert path when it
starts.

Clients that check the certificate of the server must trust the ``ca_cert.pem`` of
the cert path (or connect without checking it, like SPADE agents by default).

.. warning::

   PyJabber 0.4.x and older shipped a CA **together with its private key**, so
   anyone could sign certificates trusted by those servers. That CA is not used any
   more: if a cert path still holds it, the server replaces it with a new local CA
   and regenerates the host certificate, and it refuses to trust it for S2S.


Your own certificate
--------------------

To use a certificate from a public CA, or from the CA of your organisation, give the
certificate (PEM, followed by its chain, like ``fullchain.pem``) and its private
key. Nothing is generated then:

.. code-block:: console

  $ pyjabber --host example.com \
      --cert /etc/letsencrypt/live/example.com/fullchain.pem \
      --key /etc/letsencrypt/live/example.com/privkey.pem

.. code-block:: python

  Server(Parameters(host="example.com", cert_file="fullchain.pem", key_file="privkey.pem"))

On start, the server warns (without stopping) if the certificate is not valid for
the host, has expired, or cannot authenticate TLS clients (see below).


How servers authenticate each other
-----------------------------------

When a server has a stanza for a domain that is not its own (e.g. a message from
``alice@a.example`` to ``bob@b.example``), it opens a connection to that domain and:

1. Negotiates TLS. Each server presents its certificate and checks the other one.
   The server that opens the connection is the TLS *client*.
2. Authenticates with SASL EXTERNAL (XEP-0178): the receiving server accepts the
   connection for ``a.example`` only if the certificate presented is valid for
   ``a.example``.

A certificate is accepted if it is signed by:

* one of the CAs of the operating system (the public CAs), or
* one of the CAs given with ``--s2s_trusted_ca`` (``s2s_trusted_cas`` in
  ``Parameters``). Repeat the option for several CAs.

The local CA of a server is **not** trusted by itself: it proves nothing to other
servers unless they choose to trust it.

Stanzas wait while the connection is negotiated. If it cannot be established (the
server is unreachable, or a certificate is rejected), messages and IQ requests are
returned to their senders with a ``service-unavailable`` error.

.. note::

   Python's ``ssl`` module checks that the certificate a TLS client presents is
   meant for client authentication. Certificates whose *extended key usage* lists
   ``serverAuth`` only are rejected in the connections their server opens. This is
   the case of **Let's Encrypt certificates issued since 2026**, which no longer
   include ``clientAuth``. Such certificates work for client connections, but not
   for SASL EXTERNAL: enable Server Dialback (below), or use a private CA (below)
   or a certificate with both usages.


Server Dialback
---------------

Server Dialback (XEP-0220) authenticates a remote server without its certificate,
and is what other XMPP servers (Prosody, ejabberd...) use when certificates are not
enough. It is **disabled by default**; enable it with:

.. code-block:: console

  $ pyjabber --host example.com --cert fullchain.pem --key privkey.pem --s2s_dialback

.. code-block:: python

  Parameters(host="example.com", s2s_dialback=True)

How it works, when ``a.example`` connects to ``b.example``:

1. TLS is negotiated as usual. ``a.example`` still checks the certificate of
   ``b.example``, which must be valid for its domain.
2. ``a.example`` sends a key, generated from a secret only it knows, the two
   domains and the id of the stream (XEP-0185).
3. ``b.example`` opens a short connection to the server of ``a.example``, found
   through the DNS (or ``--s2s_route``), and asks whether that key is right.
   Only the real ``a.example`` can say yes.

Things to know:

* It relies on the DNS: whoever controls the DNS answers for ``a.example`` (or the
  ``--s2s_route`` of ``b.example``) can impersonate it. Certificates with SASL
  EXTERNAL are stronger: use them when you can.
* With dialback enabled, the incoming S2S connections **do not request the
  certificate** of the remote server (Python cannot request it without rejecting
  certificates that lack ``clientAuth``, which are the reason to use dialback),
  so every remote server authenticates with dialback, even the ones with a good
  certificate.
* The connections this server opens present its certificate only if it has
  ``clientAuth``; they use SASL EXTERNAL if the remote server offers it, and
  dialback otherwise (or if SASL EXTERNAL fails).
* Both servers must enable it. The certificate of the server that is connected
  to must still be trusted (system CAs or ``--s2s_trusted_ca``): dialback does not
  replace that check.
* Only the domain of the stream is authenticated on each connection (no
  multiplexing of several domains, XEP-0220 §2.5).


Federating your own servers (private CA)
----------------------------------------

The simplest setup for a private network (a laboratory, a multi-agent system with
several SPADE servers...) is one CA for all the servers:

1. Create the CA on one machine:

   .. code-block:: console

     $ python -c "from pyjabber.network import CertGenerator; CertGenerator.generate_ca('ca')"

2. Copy ``ca/ca_cert.pem`` and ``ca/ca_key.pem`` into the cert path of every server,
   before its first start (or delete the ``<host>_*.pem`` files there, so that they
   are generated again with the new CA). Each server signs its own certificate
   with it.
3. Start every server trusting it:

   .. code-block:: console

     $ pyjabber --host a.example --s2s_trusted_ca ca/ca_cert.pem

Keep ``ca_key.pem`` private: whoever has it can impersonate any of the servers.
Once the host certificates exist, the servers only need ``ca_cert.pem``.


Reaching the other servers
--------------------------

To reach a remote domain, the server looks up its DNS SRV records
(RFC 6120 §3.2):

.. code-block:: text

  _xmpp-server._tcp.b.example.  SRV  10 0 5269 xmpp.b.example.

and tries their targets by priority and weight, until one accepts the connection.
Without SRV records (or if the lookup fails), it connects to the domain itself, at
port 5269. A single record with target ``.`` means that the domain offers no XMPP
service: the stanzas for it are returned with ``remote-server-not-found``.

The certificate of the remote server must be valid for the domain
(``b.example``), not for the target of the SRV record (``xmpp.b.example``).

Static routes win over the DNS, and set the address and port of a domain:

.. code-block:: console

  $ pyjabber --host a.example --s2s_route b.example=10.0.0.2:5279 --s2s_route c.example=xmpp.c.example

.. code-block:: python

  Parameters(s2s_routes={"b.example": ("10.0.0.2", 5279)})

``--server_port`` sets the port where the server listens to other servers.


Example: two servers on one machine
-----------------------------------

.. code-block:: console

  $ mkdir ca && python -c "from pyjabber.network import CertGenerator; CertGenerator.generate_ca('ca')"
  $ mkdir certs-a certs-b && cp ca/*.pem certs-a && cp ca/*.pem certs-b

  $ pyjabber --host a.test --client_port 5222 --server_port 5269 --database_path a.db \
      --cert_path certs-a --s2s_trusted_ca ca/ca_cert.pem --s2s_route b.test=127.0.0.1:5279

  $ pyjabber --host b.test --client_port 5232 --server_port 5279 --database_path b.db \
      --cert_path certs-b --s2s_trusted_ca ca/ca_cert.pem --s2s_route a.test=127.0.0.1:5269

Clients of ``a.test`` connect to port 5222 and clients of ``b.test`` to 5232 (with
``a.test`` and ``b.test`` resolving to ``127.0.0.1``, e.g. in ``/etc/hosts``).

Each server needs its own database (``--database_path``, or
``--database_in_memory``): by default it is ``pyjabber.db`` in the current
directory. Both servers also try to open the admin and upload web server on port
9090: the second one logs ``address already in use`` and goes on without it.


Troubleshooting
---------------

The logs of both servers tell why a federation fails:

``certificate verify failed: unable to get local issuer certificate``
    The certificate of the other server is signed by a CA this one does not trust:
    add it with ``--s2s_trusted_ca``.

``certificate verify failed: unsuitable certificate purpose``
    The certificate of the server that opened the connection has no ``clientAuth``
    usage (see the note above): enable ``--s2s_dialback`` in both servers. With
    OpenSSL 1.1 the message is ``unsupported certificate purpose``.

``Invalid dialback key from <domain>``
    The authoritative server of that domain did not recognise the key: the
    connection did not come from it (or it restarted meanwhile).

``Unable to verify the dialback key of <domain>``
    The authoritative server of that domain could not be reached or asked: check
    its DNS records (or ``--s2s_route``) and that it has dialback enabled.

``certificate verify failed: Hostname mismatch``
    The certificate of the remote server is not valid for its domain.

``Unable to negotiate a stream with <domain>``
    The connection could not be established or authenticated: the lines before it
    say why. The stanzas waiting for it are returned to their senders.
