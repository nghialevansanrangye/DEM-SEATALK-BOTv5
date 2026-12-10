"""Durable export-attempt state shared by independent report workflows.

Only an explicit rejection permits another POST. A timeout or malformed response
leaves the attempt uncertain and must be reconciled through Report Center.
Report-specific modules own payloads, candidate filters and download validation.
"""

import json
from pathlib import Path
import uuid


class AmbiguousExport(ValueError):
    """More than one export can correspond to an attempt without a server ID."""


def definitive_rejection(error):
    """Authentication/input rejections prove that no export was accepted."""
    return bool(getattr(error, "definitive_rejection", False)) or getattr(error, "code", None) in {
        400,
        401,
        403,
        404,
        405,
        413,
        415,
        422,
        429,
    }


class ExportJournal:
    def __init__(self, path):
        self.path = Path(path) if path else None

    def save(self, state):
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + "." + uuid.uuid4().hex + ".tmp")
        try:
            temporary.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
            temporary.replace(self.path)
        finally:
            temporary.unlink(missing_ok=True)

    def resume(self):
        if self.path is None or not self.path.exists():
            return None
        state = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            raise ValueError("Export journal must contain an object.")
        if state.get("phase") == "rejected":
            self.archive("rejected")
            return None
        return state

    def archive(self, reason):
        if self.path is not None and self.path.exists():
            self.path.replace(
                self.path.with_name(
                    self.path.stem + "-" + reason + "-" + uuid.uuid4().hex + ".json"
                )
            )

    def create(self, state, callback):
        state["phase"] = "uncertain"
        self.save(state)
        try:
            result = callback()
        except Exception as error:
            if definitive_rejection(error):
                state["phase"] = "rejected"
                self.save(state)
            raise
        state["phase"] = "created"
        self.save(state)
        return result


class CandidateTracker:
    """Track candidates across polls without claiming a first row as our task.

    Two stable observations reduce races when WMS omits a task ID. They cannot prove
    ownership against an undetectable concurrent export; supplied IDs remain the
    stronger correlation mechanism.
    """

    def __init__(self, expected_id=None, observed=()):
        self.expected_id = expected_id
        self.observed = set(observed)
        self.ready_id = None

    def observe(self, matches):
        if self.expected_id is not None:
            matches = {key: row for key, row in matches.items() if key == self.expected_id}
        self.observed.update(matches)
        if len(self.observed) > 1:
            raise AmbiguousExport()
        row = matches.get(next(iter(self.observed), None))
        if row and row.get("task_status") == 2 and row.get("processed_percentage") == 100:
            if self.expected_id is not None or self.ready_id == row["task_id"]:
                return row
            self.ready_id = row["task_id"]
        else:
            self.ready_id = None
        return None
