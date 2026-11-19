"""The evidence ledger: every tool result gets an id assigned by code.

Agents cite these ids in their findings. Ids are never written by the model,
so a cited id that is not in the ledger means the model invented evidence."""

from __future__ import annotations

from typing import Any

from agents.schemas import Evidence, Specialist, ToolName


class EvidenceLedger:
    def __init__(self) -> None:
        self._items: list[Evidence] = []

    def record(self, tool: ToolName, arguments: dict[str, Any], collected_by: Specialist, result: Any) -> Evidence:
        evidence = Evidence(
            id=f"EV-{len(self._items) + 1:03d}",
            tool=tool,
            arguments=arguments,
            collected_by=collected_by,
            result=result,
        )
        self._items.append(evidence)
        return evidence

    @property
    def items(self) -> list[Evidence]:
        return list(self._items)

    def ids(self, collected_by: Specialist | None = None) -> set[str]:
        return {e.id for e in self._items if collected_by is None or e.collected_by == collected_by}

    def get(self, evidence_id: str) -> Evidence | None:
        return next((e for e in self._items if e.id == evidence_id), None)

    def unknown_ids(self, cited: list[str], collected_by: Specialist | None = None) -> list[str]:
        """Cited ids that do not exist (or, with collected_by, that this agent did not collect)."""
        known = self.ids(collected_by)
        return sorted({i for i in cited if i not in known})

    def __len__(self) -> int:
        return len(self._items)
