"""Completed results, written as they happen.

A paid run can stop for reasons that have nothing to do with the benchmark: the
budget ceiling, a dropped connection, a machine going away. If results only
existed in memory until the end, every one of those would mean paying again for
work already done, and the partial report -- which is often the interesting one,
because it is what the budget bought -- would be lost.

So each image's outcome is appended to a JSON Lines file the moment it is
scored, and a resumed run skips what is already there. The skip happens in the
evaluation layer, before any provider is called, so a resumed image costs
nothing rather than being re-requested and discarded.

JSON Lines rather than one JSON document: appending a line is atomic enough for
a single writer, and a run killed mid-write loses at most the last line instead
of corrupting the whole file. A truncated final line is dropped on load, with a
warning, rather than failing the resume.
"""
from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from .metrics import ImageOutcome, ObjectOutcome


def key_for(model: str, strategy: str, image_id: str) -> str:
    return f"{model}|{strategy}|{image_id}"


class ResultStore:
    """Append-only record of scored images, keyed by model, strategy and image."""

    def __init__(self, path: str | Path | None):
        self.path = Path(path) if path else None
        self.completed: dict[str, ImageOutcome] = {}
        self.skipped_lines = 0
        if self.path and self.path.exists():
            self._load()

    def _load(self) -> None:
        for number, line in enumerate(self.path.read_text(encoding="utf-8").splitlines(), 1):
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                # Almost certainly the final line of a run that was killed
                # mid-write. Dropping it loses one image; refusing to load would
                # lose the whole resume.
                self.skipped_lines += 1
                continue
            outcome = ImageOutcome(**{k: v for k, v in payload.items() if k != "objects"})
            outcome.objects = [ObjectOutcome(**o) for o in payload.get("objects", [])]
            self.completed[key_for(outcome.model, outcome.strategy, outcome.image_id)] = outcome

    def has(self, model: str, strategy: str, image_id: str) -> bool:
        return key_for(model, strategy, image_id) in self.completed

    def get(self, model: str, strategy: str, image_id: str) -> ImageOutcome | None:
        return self.completed.get(key_for(model, strategy, image_id))

    def add(self, outcome: ImageOutcome) -> None:
        self.completed[key_for(outcome.model, outcome.strategy, outcome.image_id)] = outcome
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = asdict(outcome)
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
            handle.flush()

    def outcomes_for(self, model: str, strategy: str) -> list[ImageOutcome]:
        return [outcome for key, outcome in self.completed.items()
                if key.startswith(f"{model}|{strategy}|")]

    def summary(self) -> dict:
        return {"completed": len(self.completed),
                "skipped_unreadable_lines": self.skipped_lines,
                "path": str(self.path) if self.path else None}
