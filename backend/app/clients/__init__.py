"""Clients for the three client systems, reached only through their APIs.

Each client takes its URL and credentials as constructor arguments (so tests
can build one against a fake server) and offers `from_settings()` for normal
use. They return the systems' JSON as plain dicts and lists; mapping those
into our own records is the ingestion layer's job, not the clients'.
"""
