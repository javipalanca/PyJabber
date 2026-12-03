=============
Control Panel
=============

When the HTTP File Upload plugin (``urn:xmpp:http:upload:0``) is enabled, as it is
by default, the server also starts a web server on port 9090 with an
administration page:

.. code-block:: text

    http://<host>:9090

From it you can list the registered users, see their rosters, create users and
delete them. The same web server serves the files uploaded with XEP-0363.

The page has no authentication: do not expose port 9090 outside a trusted network.
