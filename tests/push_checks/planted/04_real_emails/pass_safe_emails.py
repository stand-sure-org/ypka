"""Harmless look-alike: RFC 2606 example addresses, noreply bots, and non-email @ syntax."""

from dataclasses import dataclass

FIXTURE_SENDER = "alice@example.com"
FIXTURE_OTHER = "bob@example.invalid"
BOT_ADDRESS = "270459318+stand-sure-ai[bot]@users.noreply.github.com"
TOOL_SPEC = "uv@0.9.17"


@dataclass(frozen=True)
class Dummy:
    name: str
