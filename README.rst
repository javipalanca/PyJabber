.. meta::
   :canonical: https://github.com/javipalanca/PyJabber

===================================
PyJabber: The Python XMPP Server
===================================

.. image:: https://img.shields.io/pypi/v/pyjabber.svg
        :target: https://pypi.org/project/pyjabber/
        :alt: PyPI version

.. image:: https://img.shields.io/pypi/pyversions/pyjabber
        :target: https://pypi.org/project/pyjabber/
        :alt: Python versions

.. image:: https://img.shields.io/github/actions/workflow/status/javipalanca/PyJabber/python-app.yml?branch=develop
        :target: https://github.com/javipalanca/PyJabber/actions/workflows/python-app.yml
        :alt: Build status

.. image:: https://codecov.io/gh/javipalanca/PyJabber/branch/develop/graph/badge.svg
        :target: https://codecov.io/gh/javipalanca/PyJabber
        :alt: Coverage

.. image:: https://img.shields.io/github/actions/workflow/status/javipalanca/PyJabber/docs.yml?label=docs
        :target: https://javipalanca.github.io/PyJabber/
        :alt: Documentation

.. image:: https://img.shields.io/pepy/dt/pyjabber
        :target: https://www.pepy.tech/projects/pyjabber
        :alt: Total downloads

|

**PyJabber** is an XMPP (Jabber) server written in Python on top of ``asyncio``.
It aims at a small, readable and modular codebase that is easy to run, embed and
extend.

It was created to serve the `SPADE <https://github.com/javipalanca/spade>`_
multi-agent platform, but it is a general purpose XMPP server: clients, presence and
rosters, publish-subscribe, file upload, and federation with other XMPP servers.

* Free software: MIT license
* Documentation: https://javipalanca.github.io/PyJabber/
* Python 3.10 to 3.14, on Linux, macOS and Windows

------------
Installation
------------

.. code-block:: console

    $ pip install pyjabber

-----------
Quick start
-----------

From the command line
---------------------

.. code-block:: console

    $ pyjabber --host example.com

.. code-block:: text

    INFO: Certificates in ~/.local/share/pyjabber/certs (clients that check the certificate of the server must trust ca_cert.pem)
    INFO: Starting protocols...
    INFO: Serving admin webpage on http://localhost:9090
    INFO: Client domain => example.com
    INFO: Server is listening clients on [('127.0.0.1', 5222)]
    INFO: Server is listening servers on [('127.0.0.1', 5269)]
    SUCCESS: Server started...

``pyjabber --help`` lists all the options: ports, database, certificates,
federation...

From Python
-----------

``Server.start()`` is a coroutine, so the server can run on its own or as one more
task of an asyncio application:

.. code-block:: python

    import asyncio

    from pyjabber import Parameters, Server

    server = Server(Parameters(host="example.com", database_in_memory=True))
    asyncio.run(server.start())

.. code-block:: python

    async def main():
        server = Server(Parameters(host="example.com"))
        await asyncio.gather(server.start(), my_other_task())

    asyncio.run(main())

--------
Features
--------

.. list-table::
   :widths: 25 75
   :header-rows: 1

   * - Feature
     - Description
   * - TLS
     - STARTTLS (TLS 1.2 and 1.3). A local CA and the host certificate are
       generated on the first start, or use your own (``--cert``/``--key``)
   * - Authentication
     - SASL PLAIN for clients, SASL EXTERNAL for servers. Users stored with bcrypt
   * - Roster and presence
     - Contacts, subscriptions, initial and directed presence, presence broadcast
       and probes, also with contacts of other servers (RFC 6121)
   * - Offline messages
     - Messages to offline users are kept and delivered when they log in
       (``--message_persistence``)
   * - Federation
     - Server-to-server connections with certificates (SASL EXTERNAL) or Server
       Dialback, remote servers found through DNS SRV records or static routes.
       See `Certificates and federation
       <https://javipalanca.github.io/PyJabber/federation.html>`_
   * - Admin panel
     - Web page to manage users, on port 9090 (no authentication: keep it in a
       trusted network)
   * - Storage
     - SQLite (file or in memory) through SQLAlchemy, with Alembic migrations

XEPs
----

.. list-table::
   :widths: 25 75
   :header-rows: 1

   * - XEP
     - Description
   * - `XEP-0004 <https://xmpp.org/extensions/xep-0004.html>`_
     - Data Forms
   * - `XEP-0009 <https://xmpp.org/extensions/xep-0009.html>`_
     - Jabber-RPC
   * - `XEP-0030 <https://xmpp.org/extensions/xep-0030.html>`_
     - Service Discovery
   * - `XEP-0060 <https://xmpp.org/extensions/xep-0060.html>`_
     - Publish-Subscribe
   * - `XEP-0077 <https://xmpp.org/extensions/xep-0077.html>`_
     - In-Band Registration
   * - `XEP-0160 <https://xmpp.org/extensions/xep-0160.html>`_
     - Best Practices for Handling Offline Messages
   * - `XEP-0178 <https://xmpp.org/extensions/xep-0178.html>`_
     - Best Practices for Use of SASL EXTERNAL with Certificates
   * - `XEP-0185 <https://xmpp.org/extensions/xep-0185.html>`_
     - Dialback Key Generation and Validation
   * - `XEP-0199 <https://xmpp.org/extensions/xep-0199.html>`_
     - XMPP Ping
   * - `XEP-0220 <https://xmpp.org/extensions/xep-0220.html>`_
     - Server Dialback (``--s2s_dialback``)
   * - `XEP-0363 <https://xmpp.org/extensions/xep-0363.html>`_
     - HTTP File Upload

-------
Credits
-------

* Aarón Raya López (author)
* Javi Palanca (maintainer)
* Manel Soler Sanz (contributor)
