"""The read-only portion of the Explorer source contract."""
from typing import Any, Protocol


class LibrarySourceAdapter(Protocol):
    name: str

    def snapshot(self, project: str | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Return project and asset rows in the existing Explorer format."""
        ...
