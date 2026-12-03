PyJabber
########

PyJabber is an :ref:`MIT licensed <license>` XMPP (Jabber) server written in
Python on top of ``asyncio``, for Python 3.10 to 3.14.

PyJabber is built upon three principles:

**A small, readable codebase**
    Few dependencies, all of them well-established packages, and code that is
    easy to follow and to change.

**Decoupled plugins**
    XMPP grows through XEPs (XMPP Extension Protocols), each one an independent
    feature. PyJabber organises its plugins the same way, so the server can be
    extended without touching the rest of it.

**Asyncio based**
    A single-threaded event loop handles many simultaneous connections, and the
    server is a coroutine that can run inside any other asyncio application.

It was created to serve the `SPADE <https://github.com/javipalanca/spade>`_
multi-agent platform, but it is a general purpose XMPP server.


Quick start
-----------

.. code-block:: console

    $ pip install pyjabber
    $ pyjabber --host example.com

or from Python:

.. code-block:: python

    import asyncio

    from pyjabber import Parameters, Server

    server = Server(Parameters(host="example.com"))
    asyncio.run(server.start())

See :doc:`usage` for all the options.


Contents
--------

.. toctree::
    :maxdepth: 2

    installation
    usage
    federation
    webpage
    architecture
    api/index
    history
    contributing
    authors
    licence


Credits
-------

**Author:**
    - Aarón Raya López (`Webpage <https://dinothor.github.io/>`_)

**Maintainer:**
    - Javi Palanca (`GitHub <https://github.com/javipalanca>`_)

**Contributors:**
    - Manel Soler Sanz (`Webpage <https://sosanzma.github.io/>`_)
