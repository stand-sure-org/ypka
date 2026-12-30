"""Planted failure: sibling ypka module imports (violates D8 standalone / D12 email isolation)."""

from ypka.email import index

from ..digest import carry

__all__ = ["carry", "index"]
