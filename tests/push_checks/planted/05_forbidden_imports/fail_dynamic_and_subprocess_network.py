"""Planted failure: dynamic network import & network CLI subprocess in pace."""

import importlib
import subprocess


def sneaky_connect() -> None:
    mod = importlib.import_module("socket")
    _ = __import__("httpx")
    subprocess.run(["curl", "https://example.com"], check=False)
    _ = mod
