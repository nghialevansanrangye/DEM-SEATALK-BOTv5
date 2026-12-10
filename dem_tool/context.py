"""Explicit dependencies for one authenticated workspace HTTP server."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import positive_int
from .repository import WorkspaceRepository


@dataclass
class WorkspaceContext:
    data_dir: Path
    public_dir: Path
    controller: Any = None
    max_rows: int = field(default_factory=lambda: positive_int("DEM_MAX_ROWS", 50000))
    max_bytes: int = field(
        default_factory=lambda: positive_int("DEM_MAX_UPLOAD_MB", 20) * 1024 * 1024
    )
    repository: WorkspaceRepository = field(init=False)

    def __post_init__(self):
        self.data_dir = Path(self.data_dir)
        self.public_dir = Path(self.public_dir)
        self.repository = WorkspaceRepository(self.data_dir)
        self.repository.initialize()
