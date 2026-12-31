"""Durable records for AI-assisted content management (Content MCP).

Five tables, and the distinction between them is the design:

* :class:`ContentBatch` and :class:`ContentChange` are **editorial proposals**. A change is one
  field of one existing resource, with the value it was proposed against (its *baseline*) and the
  value proposed. Proposals are durable: they survive conversations, nothing about them is public,
  and preparing one never writes to a page, a snippet or a setting.
* :class:`ContentOperation` is a **short-lived publication or restoration authorisation** plus,
  once executed, its permanent audit record. A prepared operation names an exact selection, is
  bound to its user, OAuth client, baseline state and impact, and expires.
  :class:`ContentOperationItem` is the field-level before/after record of an executed operation.
* :class:`TechnicalSource` is the **evidence registry**: who said what, where, about which
  catalogue claim. Rows are never overwritten; a newer source *supersedes* an older one and both
  remain.

Every row is written by :mod:`sitecontent` services, never by an admin form: the Wagtail views
for these models are read-only (``sitecontent.wagtail_hooks``).
"""
from __future__ import annotations

import uuid

from django.conf import settings
from django.db import IntegrityError, models, transaction
from django.utils import timezone

from catalog.models import SOURCE_TYPES


def _reference(prefix: str) -> str:
    """A short human-readable reference, e.g. ``CB-20261226-7F3A``. Not a secret, not an id."""
    return f"{prefix}-{timezone.now():%Y%m%d}-{uuid.uuid4().hex[:4].upper()}"


#: How many references are drawn before giving up. One draw collides with an existing row with
#: probability (rows recorded that day) / 65,536, so even a very busy day needs a second draw
#: rarely and a third almost never; running out means something else is wrong.
REFERENCE_ATTEMPTS = 8


def _is_reference_collision(error: IntegrityError) -> bool:
    """Whether the database refused the row because its ``reference`` is already taken."""
    constraint = getattr(getattr(error.__cause__, "diag", None), "constraint_name", None) or ""
    return constraint.endswith("_reference_key") or "(reference)=" in str(error)


class ReferencedModel(models.Model):
    """A record that names itself with a short reference the first time it is saved.

    The reference has four random hexadecimal digits after the date: 65,536 values a day, on a
    unique column. Two records of one day therefore sometimes draw the same value. When that
    happens the insert is tried again with a fresh reference instead of failing the person's
    action. Each try is its own savepoint, so a collision leaves the surrounding transaction
    usable, and any other integrity error is raised unchanged.
    """

    class Meta:
        abstract = True

    def reference_prefix(self) -> str:
        raise NotImplementedError

    def save(self, *args, **kwargs):
        if self.reference:
            return super().save(*args, **kwargs)
        for attempt in range(1, REFERENCE_ATTEMPTS + 1):
            self.reference = _reference(self.reference_prefix())
            try:
                with transaction.atomic():
                    return super().save(*args, **kwargs)
            except IntegrityError as error:
                self.reference = ""
                if attempt == REFERENCE_ATTEMPTS or not _is_reference_collision(error):
                    raise


class ContentBatch(ReferencedModel):
    """A named set of proposed changes, prepared together (for example: "LG catalogue update")."""

    OPEN, CLOSED = "open", "closed"
    STATUSES = [(OPEN, "Open"), (CLOSED, "Closed")]

    uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    reference = models.CharField(max_length=40, unique=True, editable=False)
    title = models.CharField(max_length=200, blank=True)
    notes = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=STATUSES, default=OPEN)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created_by_username = models.CharField(max_length=150, blank=True)
    oauth_client_id = models.CharField(max_length=64, blank=True)
    oauth_client_name = models.CharField(max_length=120, blank=True)
    channel = models.CharField(max_length=20, default="mcp")
    created = models.DateTimeField(default=timezone.now, editable=False)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created"]
        verbose_name = "content batch"
        verbose_name_plural = "content batches"

    def __str__(self):
        return f"{self.reference} {self.title}".strip()

    def reference_prefix(self) -> str:
        return "CB"


class ContentChange(models.Model):
    """One proposed value for one allowlisted field of one existing resource.

    ``baseline_value`` is the live value the proposal was written against, read from the database
    by the server -- never supplied by the client. Publication refuses a change whose baseline no
    longer matches the live value: somebody else changed that field in the meantime.
    """

    PROPOSED, PUBLISHED, SUPERSEDED, WITHDRAWN = "proposed", "published", "superseded", "withdrawn"
    STATUSES = [(PROPOSED, "Proposed"), (PUBLISHED, "Published"), (SUPERSEDED, "Superseded"),
                (WITHDRAWN, "Withdrawn")]
    SET, CREATE = "set", "create"
    KINDS = [(SET, "Set a field"), (CREATE, "Create an item in an existing collection")]

    uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    batch = models.ForeignKey(ContentBatch, on_delete=models.CASCADE, related_name="changes")
    kind = models.CharField(max_length=10, choices=KINDS, default=SET)
    resource_type = models.CharField(max_length=30)
    #: The resource's own primary key; empty for an item still to be created.
    object_pk = models.PositiveIntegerField(null=True, blank=True)
    #: Human-readable resource id at proposal time, e.g. ``supply:cassette/lg``.
    resource_id = models.CharField(max_length=200)
    #: The publication boundary: the object whose revision is published (``productcategory:3``).
    boundary = models.CharField(max_length=60)
    #: For a proposed NEW catalogue relationship (kind=create, resource_type=supply): the stable
    #: identity of the cell it would create, ``productcategory:<pk>/brand:<pk>``. Primary keys,
    #: so a renamed slug never redirects a proposal to another cell. Empty for everything else.
    target_key = models.CharField(max_length=80, blank=True, default="")
    field = models.CharField(max_length=60)
    baseline_value = models.JSONField(null=True, blank=True)
    proposed_value = models.JSONField(null=True, blank=True)
    #: Live revision of the boundary when the proposal was written (None for non-revisioned data).
    baseline_live_revision_id = models.PositiveIntegerField(null=True, blank=True)
    rationale = models.TextField(blank=True)
    status = models.CharField(max_length=12, choices=STATUSES, default=PROPOSED)
    sources = models.ManyToManyField("TechnicalSource", blank=True, related_name="changes")
    published_in = models.ForeignKey("ContentOperation", null=True, blank=True,
                                     on_delete=models.SET_NULL, related_name="published_changes")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created_by_username = models.CharField(max_length=150, blank=True)
    oauth_client_id = models.CharField(max_length=64, blank=True)
    created = models.DateTimeField(default=timezone.now, editable=False)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created", "pk"]
        indexes = [models.Index(fields=["boundary", "status"]),
                   models.Index(fields=["resource_type", "object_pk"]),
                   models.Index(fields=["target_key", "status"], name="contentchange_target_idx")]
        constraints = [
            # One active proposal to create a given cell per batch: proposing it again replaces
            # (supersedes) the earlier one, so a batch never holds two contradictory creations.
            models.UniqueConstraint(
                fields=["batch", "target_key"],
                condition=models.Q(status="proposed", kind="create") & ~models.Q(target_key=""),
                name="one_active_creation_per_cell_per_batch"),
        ]

    def __str__(self):
        return f"{self.resource_id} {self.field}"


class TechnicalSource(ReferencedModel):
    """One piece of evidence for a catalogue claim.

    The status is recorded **as asserted** by the person or AI client that recorded it
    (``verification_basis``); the server does not fetch or read external documents and never
    claims to have verified anything itself.
    """

    VERIFIED = "verified"
    PARTIAL = "partially_verified"
    REQUIRES_CONFIRMATION = "requires_confirmation"
    CONFLICTING = "conflicting"
    SUPERSEDED = "superseded"
    STATUSES = [(VERIFIED, "Verified"), (PARTIAL, "Partially verified"),
                (REQUIRES_CONFIRMATION, "Requires confirmation"), (CONFLICTING, "Conflicting"),
                (SUPERSEDED, "Superseded")]
    #: Statuses that count as evidence for publishing a new or materially changed claim.
    SUPPORTING = (VERIFIED, PARTIAL)

    uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    reference = models.CharField(max_length=40, unique=True, editable=False)
    supply = models.ForeignKey("catalog.Supply", null=True, blank=True, on_delete=models.SET_NULL,
                               related_name="technical_sources")
    #: The catalogue cell the evidence is about, by identity. Set for sources recorded for a
    #: PROPOSED new relationship (``supply`` is then empty until publication creates the row, and
    #: is set in the same transaction). Empty on sources recorded before catalogue expansion.
    category = models.ForeignKey("catalog.ProductCategory", null=True, blank=True,
                                 on_delete=models.SET_NULL, related_name="+")
    brand = models.ForeignKey("catalog.Brand", null=True, blank=True, on_delete=models.SET_NULL,
                              related_name="+")
    #: Kept as plain values too, so the record still says what it was about if the row goes.
    category_slug = models.CharField(max_length=60, blank=True)
    brand_slug = models.CharField(max_length=60, blank=True)
    manufacturer = models.CharField(max_length=120, blank=True)
    title = models.CharField(max_length=300)
    url = models.URLField(max_length=500, blank=True)
    document_type = models.CharField(max_length=30, choices=SOURCE_TYPES, default="unknown")
    market = models.CharField(max_length=120, blank=True)
    publication_year = models.PositiveSmallIntegerField(null=True, blank=True)
    edition = models.CharField(max_length=120, blank=True)
    pages = models.CharField(max_length=120, blank=True)
    models_covered = models.CharField(max_length=500, blank=True)
    applies_to_field = models.CharField(max_length=60, blank=True)
    claim = models.TextField(blank=True)
    verified_on = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=24, choices=STATUSES, default=REQUIRES_CONFIRMATION)
    verification_basis = models.CharField(max_length=40, default="client_assertion", editable=False)
    notes = models.TextField(blank=True)
    supersedes = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="superseded_by")
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL,
                                    related_name="+")
    recorded_by_username = models.CharField(max_length=150, blank=True)
    oauth_client_id = models.CharField(max_length=64, blank=True)
    oauth_client_name = models.CharField(max_length=120, blank=True)
    channel = models.CharField(max_length=20, default="mcp")
    created = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ["-created", "-pk"]
        verbose_name = "technical source"

    def __str__(self):
        return f"{self.reference} {self.title}"

    def reference_prefix(self) -> str:
        return "SRC"


class ContentOperation(ReferencedModel):
    """A prepared publication or restoration, and -- once executed -- its permanent record."""

    PUBLISH, RESTORE = "publish", "restore"
    OPERATIONS = [(PUBLISH, "Publication"), (RESTORE, "Restoration")]
    PREPARED, EXECUTED, CANCELLED, EXPIRED, FAILED = (
        "prepared", "executed", "cancelled", "expired", "failed")
    STATES = [(PREPARED, "Prepared"), (EXECUTED, "Executed"), (CANCELLED, "Cancelled"),
              (EXPIRED, "Expired"), (FAILED, "Failed")]

    uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    reference = models.CharField(max_length=40, unique=True, editable=False)
    operation = models.CharField(max_length=10, choices=OPERATIONS)
    policy = models.CharField(max_length=30)
    state = models.CharField(max_length=10, choices=STATES, default=PREPARED)
    batch = models.ForeignKey(ContentBatch, null=True, blank=True, on_delete=models.SET_NULL,
                              related_name="operations")
    restores = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT,
                                 related_name="restorations")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL,
                             related_name="+")
    username = models.CharField(max_length=150, blank=True)
    oauth_client_id = models.CharField(max_length=64, blank=True)
    oauth_client_name = models.CharField(max_length=120, blank=True)
    channel = models.CharField(max_length=20, default="mcp")
    approval_mechanism = models.CharField(max_length=60, blank=True)
    #: ContentChange uuids for a publication; operation item pks for a restoration.
    selection = models.JSONField(default=list)
    #: The patches the confirmation covers, exactly as they will be applied.
    patches = models.JSONField(default=list)
    summary = models.JSONField(default=dict)
    impact = models.CharField(max_length=64)
    created = models.DateTimeField(default=timezone.now, editable=False)
    expires = models.DateTimeField()
    executed_at = models.DateTimeField(null=True, blank=True)
    result = models.JSONField(null=True, blank=True)
    failure = models.TextField(blank=True)

    class Meta:
        ordering = ["-created"]
        verbose_name = "content operation"
        permissions = [
            ("view_content", "Can read and audit content through Content MCP"),
            ("propose_content", "Can prepare content proposals and record sources"),
            ("publish_content", "Can publish prepared content changes"),
            ("restore_content", "Can restore content from a previous operation"),
            ("expand_catalogue", "Can propose and publish new brand-category relationships"),
        ]

    def __str__(self):
        return f"{self.reference} ({self.get_operation_display()}, {self.state})"

    def reference_prefix(self) -> str:
        return "PUB" if self.operation == self.PUBLISH else "RST"

    @property
    def expired(self) -> bool:
        return timezone.now() >= self.expires


class ContentOperationItem(models.Model):
    """One field changed by an executed operation: what it was, what it became, and where."""

    operation = models.ForeignKey(ContentOperation, on_delete=models.CASCADE, related_name="items")
    change = models.ForeignKey(ContentChange, null=True, blank=True, on_delete=models.SET_NULL,
                               related_name="operation_items")
    restores_item = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL,
                                      related_name="restored_by")
    kind = models.CharField(max_length=10, default=ContentChange.SET)
    resource_type = models.CharField(max_length=30)
    object_pk = models.PositiveIntegerField(null=True, blank=True)
    resource_id = models.CharField(max_length=200)
    boundary = models.CharField(max_length=60)
    field = models.CharField(max_length=60)
    before_value = models.JSONField(null=True, blank=True)
    after_value = models.JSONField(null=True, blank=True)
    live_revision_before = models.PositiveIntegerField(null=True, blank=True)
    live_revision_after = models.PositiveIntegerField(null=True, blank=True)
    draft_revision_before = models.PositiveIntegerField(null=True, blank=True)
    draft_revision_after = models.PositiveIntegerField(null=True, blank=True)
    source_references = models.JSONField(default=list)

    class Meta:
        ordering = ["pk"]

    def __str__(self):
        return f"{self.resource_id} {self.field}"
