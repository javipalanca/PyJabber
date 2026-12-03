.. _Installation:

============
Installation
============

PyJabber needs Python 3.10 or newer, on Linux, macOS or Windows.


Stable release
--------------

.. code-block:: console

    $ pip install pyjabber

This installs the most recent stable release, with the ``pyjabber`` command.


From sources
------------

The sources are in the `GitHub repository`_:

.. code-block:: console

    $ git clone https://github.com/javipalanca/PyJabber.git
    $ cd PyJabber
    $ pip install .

For development, with `uv`_:

.. code-block:: console

    $ uv sync --extra test
    $ uv run pytest

.. _GitHub repository: https://github.com/javipalanca/PyJabber
.. _uv: https://docs.astral.sh/uv/
