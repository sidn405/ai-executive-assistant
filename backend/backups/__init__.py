"""Encrypted copies of the database, kept with another company (docs/BACKUPS.md).

A separate program, because it reads every business's records. It has its own database login,
which can only read, and no part of the app that answers the public ever holds it.
"""
