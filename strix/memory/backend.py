"""Storage boundary for operator-approved summaries. Review and retention belong to Strix."""

import json
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from typing import Literal, Protocol
from uuid import uuid4


type EngagementId = str
type RunId = str


def _validate_id(value: object) -> None:
    if not isinstance(value, str) or not value or value != value.strip() or not value.isprintable():
        raise ValueError("Expected a non-empty, canonical archive identifier")


@dataclass(frozen=True, slots=True)
class ApprovedSummary:
    """Final redacted fields from review. The caller must obtain approval before saving."""

    engagement_id: EngagementId
    asset_id: str | None
    run_id: RunId
    summary: str
    status: Literal["completed"]
    follow_up: str
    archived_at: datetime
    redaction_version: str

    def __post_init__(self) -> None:
        _validate_id(self.engagement_id)
        _validate_id(self.run_id)
        if self.asset_id is not None:
            _validate_id(self.asset_id)
        if self.status != "completed":
            raise ValueError("Only completed runs can be archived")
        if len(self.summary) > 2000 or len(self.follow_up) > 1000:
            raise ValueError("Approved summary or follow-up exceeds its character limit")
        if self.archived_at.utcoffset() is None:
            raise ValueError("Archive time must include a timezone")
        _validate_id(self.redaction_version)

    @property
    def search_text(self) -> str:
        """Return the combined summary and follow-up text indexed for keyword recall."""
        return f"{self.summary}\n{self.follow_up}"


@dataclass(frozen=True, slots=True)
class MemoryVector:
    """Optional precomputed embedding vector stored alongside a memory record."""

    model_id: str
    dimensions: int
    values: tuple[float, ...]

    def __post_init__(self) -> None:
        _validate_id(self.model_id)
        if not self.values or len(self.values) != self.dimensions:
            raise ValueError("Vector length must match its declared dimensions")


@dataclass(frozen=True, slots=True)
class MemoryRecord:
    """Assign the key once. Retain it when editing or re-importing the same summary."""

    summary: ApprovedSummary
    summary_key: str = field(default_factory=lambda: uuid4().hex)
    vector: MemoryVector | None = None

    def __post_init__(self) -> None:
        _validate_id(self.summary_key)
        if type(self.summary) is not ApprovedSummary:
            raise TypeError("Only operator-approved summaries can be archived")

    @property
    def record_id(self) -> str:
        """Return the deterministic SHA-256 archive identifier for this record."""
        identity = (self.summary.engagement_id, self.summary.run_id, self.summary_key)
        return sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class RecallFilter:
    """Omit text to list records. Omit both asset restrictions to include all assets."""

    text: str | None = None
    run_id: RunId | None = None
    record_id: str | None = None
    asset_id: str | None = None
    ungrouped: bool = False
    vector: MemoryVector | None = None

    def __post_init__(self) -> None:
        if self.ungrouped and self.asset_id is not None:
            raise ValueError("Choose an asset or ungrouped summaries, not both")
        for value in (self.run_id, self.record_id, self.asset_id):
            if value is not None:
                _validate_id(value)

    def matches(self, engagement: EngagementId, record: MemoryRecord) -> bool:
        """Return whether record belongs to engagement and satisfies metadata filters."""
        return (
            record.summary.engagement_id == engagement
            and (self.run_id is None or record.summary.run_id == self.run_id)
            and (self.record_id is None or record.record_id == self.record_id)
            and (self.asset_id is None or record.summary.asset_id == self.asset_id)
            and (not self.ungrouped or record.summary.asset_id is None)
        )


@dataclass(frozen=True, slots=True)
class RecallHit:
    """Single search result pairing a record identifier, summary, and optional score."""

    record_id: str
    summary: ApprovedSummary
    score: float | None = None


def validate_save(engagement: EngagementId, record: MemoryRecord) -> None:
    """Validate engagement scope and record type before persisting to storage."""
    _validate_id(engagement)
    if type(record) is not MemoryRecord:
        raise TypeError("Only approved memory records can be archived")
    if record.summary.engagement_id != engagement:
        raise ValueError("Summary belongs to a different engagement")


def validate_keyword_search(engagement: EngagementId, filters: RecallFilter, limit: int) -> None:
    """Validate engagement scope, filter type, and limit for keyword search."""
    _validate_id(engagement)
    if type(filters) is not RecallFilter:
        raise TypeError("Expected a RecallFilter")
    if type(limit) is not int or limit <= 0:
        raise ValueError("Search limit must be a positive integer")
    if filters.vector is not None:
        raise NotImplementedError("This backend supports keyword search only")


class MemoryBackend(Protocol):
    """One explicit engagement per operation. Close releases the entire backend."""

    async def save(self, engagement: EngagementId, record: MemoryRecord) -> None:
        """Store or update an approved record scoped to engagement."""
        ...

    async def search(
        self, engagement: EngagementId, filters: RecallFilter, *, limit: int
    ) -> list[RecallHit]:
        """Query archived summaries within engagement up to limit hits."""
        ...

    async def close(self) -> None:
        """Release backend resources and disallow subsequent operations."""
        ...
