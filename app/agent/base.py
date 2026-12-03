from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from app.models.issue import IssueCreate


class AIProvider(ABC):
    """Interface for issue planning, separate from task patch generation."""

    @abstractmethod
    def generate_plan(
        self,
        issue: IssueCreate,
        repository: Any,
    ) -> dict[str, Any]:
        """Return a deterministic structure for the planned work."""
