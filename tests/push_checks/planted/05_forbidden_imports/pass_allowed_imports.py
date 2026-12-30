"""Harmless look-alike: allowed stdlib, Quartz idle-seconds query, ypka.learn, and comments.

Docstrings and comments mentioning socket, urllib, curl, ApplicationServices, or ypka.email
must NOT trigger the forbidden-import check.
"""

import datetime
import json
import pathlib
import secrets
import sqlite3

from Quartz import CGEventSourceSecondsSinceLastEventType
from ypka.learn import NaiveBayes

# Never import socket, httpx, or ypka.email here.
__all__ = [
    "CGEventSourceSecondsSinceLastEventType",
    "NaiveBayes",
    "datetime",
    "json",
    "pathlib",
    "secrets",
    "sqlite3",
]
