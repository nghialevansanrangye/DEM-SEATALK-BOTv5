"""Release identity and user-writable storage, separate from bundled assets."""

import os
import sys
from pathlib import Path

VERSION = "1.0.0-beta.31"


def data_directory(root):
    if getattr(sys, "frozen", False):
        return Path(os.environ["LOCALAPPDATA"]) / "DEM Workspace" / "data"
    return Path(root) / "data"
