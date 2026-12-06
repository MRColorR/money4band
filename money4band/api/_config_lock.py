"""Serialize config and Docker mutations for the installation the API serves."""

from threading import Lock

config_write_lock = Lock()
