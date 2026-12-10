"""LawHistory adapter interface. Two backends share one contract."""
from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


class LawHistoryError(RuntimeError):
    pass


@runtime_checkable
class LawHistory(Protocol):
    name: str

    def call(self, tool: str, **arguments: Any) -> dict:
        """Raw tool answer: {"structured": dict, "text": str, "cached": bool}."""
        ...

    def list_jurisdictions(self, jurisdiction: str | None = None) -> dict: ...

    def find_provision(self, query: str, jurisdiction: str = "united-states") -> dict: ...

    def phrase_history(self, query: str, jurisdiction: str = "united-states",
                       max_results: int = 25) -> dict: ...

    def provision_history(self, path: str) -> dict: ...

    def read_law(self, path: str, date: str | None = None, include_text: bool = True) -> dict: ...

    def stats(self) -> dict: ...
