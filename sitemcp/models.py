"""Upload batches, their photographs, and the durable record of what was published.

Three ideas hold this together:

* A batch is **private until a person approves it**. Originals live outside MEDIA_ROOT, no Wagtail
  Image exists for them, and nothing a visitor can reach knows they are there.
* **Only an explicit human approval publishes.** No tool, no signal and no background job creates a
  FieldPhoto. The approval path is one method, and it is the only caller.
* **The audit record outlives the batch.** PhotoBatch and PhotoBatchItem are temporary by design and
  get cleaned up; PublicationRecord is not, so "who published this photograph, when, and what did
  they confirm" survives long after the batch is gone.
"""
from __future__ import annotations

import secrets
import uuid

from django.conf import settings
from django.db import models, transaction
from django.utils import timezone

from . import privacy
# Django finds an app's models through this module, so the OAuth tables are imported here. They
# live in oauth.py because they belong to the authorization server, not to the gallery workflow.
from .oauth import AccessToken, AuthorizationCode, OAuthClient  # noqa: F401

#: How long an upload link stays usable. Short: it is a capability, not a page.
UPLOAD_WINDOW = timezone.timedelta(hours=24)

#: Decided with Opal; see review/mcp-phase0-addendum.md.
RETENTION = {
    "approved_original": timezone.timedelta(days=7),
    "rejected": timezone.timedelta(days=7),
    "abandoned_batch": timezone.timedelta(days=30),
    "completed_batch": timezone.timedelta(days=180),
}

MAX_ITEMS_PER_BATCH = 50


def _token() -> str:
    return secrets.token_urlsafe(32)


class PhotoBatch(models.Model):
    """One upload session: a private place to put photographs while they are being prepared."""

    DRAFT = "draft"                # created, nothing uploaded yet
    UPLOADING = "uploading"        # at least one photograph received
    PROCESSING = "processing"      # metadata being generated
    REVIEW = "review"              # waiting for a person
    COMPLETED = "completed"        # the person finished with it
    CANCELLED = "cancelled"
    STATUSES = [(s, s) for s in (DRAFT, UPLOADING, PROCESSING, REVIEW, COMPLETED, CANCELLED)]

    uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                              related_name="photo_batches")
    title = models.CharField(max_length=120, blank=True,
                             help_text="Optional label, e.g. 'Jebel Ali rooftop, December'")
    status = models.CharField(max_length=16, choices=STATUSES, default=DRAFT)

    # The upload capability. Stored hashed: the token is shown once, when the batch is created.
    upload_token_hash = models.CharField(max_length=128, editable=False)
    upload_expires = models.DateTimeField()

    # The privacy confirmation. No photograph is accepted until this is set, and it is set only by
    # a person ticking the box on the upload page, never by an MCP tool.
    privacy_notice_version = models.CharField(max_length=32, default=privacy.CURRENT_VERSION)
    privacy_confirmed_at = models.DateTimeField(null=True, blank=True, editable=False)
    privacy_confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                             on_delete=models.SET_NULL, related_name="+",
                                             editable=False)

    created = models.DateTimeField(default=timezone.now, editable=False)
    updated = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-created", "-pk"]
        verbose_name = "Photo batch"
        verbose_name_plural = "Photo batches"

    def __str__(self):
        return self.title or f"Batch {self.uuid}"

    # -------------------------------------------------------------- creation
    @classmethod
    def start(cls, owner, title: str = "") -> tuple["PhotoBatch", str]:
        """Create a batch and return it with its one-time upload token."""
        from django.contrib.auth.hashers import make_password
        token = _token()
        batch = cls.objects.create(
            owner=owner, title=title.strip()[:120],
            upload_token_hash=make_password(token),
            upload_expires=timezone.now() + UPLOAD_WINDOW)
        return batch, token

    def token_matches(self, token: str) -> bool:
        from django.contrib.auth.hashers import check_password
        return bool(token) and check_password(token, self.upload_token_hash)

    @property
    def upload_expired(self) -> bool:
        return timezone.now() >= self.upload_expires

    def upload_allowed(self, user) -> tuple[bool, str]:
        """Whether this user may add photographs right now, and why not if they may not.

        Ownership is checked here rather than only in the view, so a second caller cannot reach
        another person's batch by holding its id.
        """
        if self.owner_id != getattr(user, "pk", None):
            return False, "This upload link belongs to another user."
        if self.status in (self.COMPLETED, self.CANCELLED):
            return False, "This batch is closed."
        if self.upload_expired:
            return False, "This upload link has expired."
        if not self.privacy_confirmed_at:
            return False, "The privacy confirmation has not been given."
        if self.items.count() >= MAX_ITEMS_PER_BATCH:
            return False, f"A batch holds at most {MAX_ITEMS_PER_BATCH} photographs."
        return True, ""

    def confirm_privacy(self, user, version: str = privacy.CURRENT_VERSION) -> None:
        """Record that a person read the notice and ticked the box. Enforced server-side."""
        privacy.notice(version)          # unknown version raises rather than being stored
        self.privacy_notice_version = version
        self.privacy_confirmed_at = timezone.now()
        self.privacy_confirmed_by = user
        self.save(update_fields=["privacy_notice_version", "privacy_confirmed_at",
                                 "privacy_confirmed_by", "updated"])

    # -------------------------------------------------------------- status
    def counts(self) -> dict:
        counts = {status: 0 for status, _ in PhotoBatchItem.STATUSES}
        for row in self.items.values("status").annotate(n=models.Count("pk")):
            counts[row["status"]] = row["n"]
        counts["total"] = sum(counts.values())
        return counts

    def refresh_status(self) -> None:
        """Move the batch along once its items settle. Never moves a closed batch."""
        if self.status in (self.COMPLETED, self.CANCELLED):
            return
        counts = self.counts()
        if not counts["total"]:
            new = self.DRAFT
        elif counts[PhotoBatchItem.PENDING]:
            new = self.PROCESSING
        else:
            new = self.REVIEW
        if new != self.status:
            self.status = new
            self.save(update_fields=["status", "updated"])


class PhotoBatchItem(models.Model):
    """One uploaded photograph, waiting in private storage.

    It holds *suggested* metadata. Suggestions are editable and carry no authority: the fields are
    copied onto a FieldPhoto only when a person approves the item, and whatever they edited is what
    gets copied.
    """

    PENDING = "pending"        # uploaded, not yet described
    READY = "ready"            # described, waiting for a person
    FAILED = "failed"          # description failed; the photograph is fine, the metadata is not
    APPROVED = "approved"      # published
    REJECTED = "rejected"
    STATUSES = [(s, s) for s in (PENDING, READY, FAILED, APPROVED, REJECTED)]

    uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    batch = models.ForeignKey(PhotoBatch, on_delete=models.CASCADE, related_name="items")
    position = models.PositiveIntegerField(default=0)

    original_name = models.CharField(max_length=255)
    stored_name = models.CharField(max_length=255, editable=False,
                                   help_text="File name inside the batch's private directory")
    content_type = models.CharField(max_length=60, blank=True)
    byte_size = models.PositiveBigIntegerField(default=0)
    width = models.PositiveIntegerField(default=0)
    height = models.PositiveIntegerField(default=0)
    #: SHA-256 of the stored (EXIF-stripped, orientation-corrected) bytes, for duplicate detection.
    sha256 = models.CharField(max_length=64, db_index=True)

    status = models.CharField(max_length=12, choices=STATUSES, default=PENDING)
    error = models.CharField(max_length=300, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)

    # Suggestions, named exactly as the FieldPhoto fields they feed.
    title_en = models.CharField(max_length=120, blank=True)
    title_ar = models.CharField(max_length=120, blank=True)
    alt_en = models.CharField(max_length=200, blank=True)
    alt_ar = models.CharField(max_length=200, blank=True)
    caption_en = models.CharField(max_length=200, blank=True)
    caption_ar = models.CharField(max_length=200, blank=True)
    category = models.ForeignKey("core.GalleryCategory", null=True, blank=True,
                                 on_delete=models.SET_NULL, related_name="+")
    metadata_source = models.CharField(max_length=20, blank=True,
                                       help_text="Which provider suggested the metadata, if any")

    published_photo = models.ForeignKey("core.FieldPhoto", null=True, blank=True,
                                        on_delete=models.SET_NULL, related_name="+", editable=False)
    reviewed_at = models.DateTimeField(null=True, blank=True, editable=False)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                    on_delete=models.SET_NULL, related_name="+", editable=False)

    created = models.DateTimeField(default=timezone.now, editable=False)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["position", "pk"]
        verbose_name = "Photo batch item"
        verbose_name_plural = "Photo batch items"
        constraints = [
            models.UniqueConstraint(fields=["batch", "sha256"], name="unique_photo_per_batch"),
        ]

    def __str__(self):
        return self.title_en or self.original_name

    @property
    def path(self):
        from .storage import item_path
        return item_path(self.batch.uuid, self.stored_name)

    def metadata(self) -> dict:
        return {field: getattr(self, field) for field in
                ("title_en", "title_ar", "alt_en", "alt_ar", "caption_en", "caption_ar")}

    def is_publishable(self) -> tuple[bool, str]:
        """Whether this item may become a FieldPhoto. Metadata quality is a person's call, not
        a gate; the gates here are about state, not content."""
        if self.status == self.APPROVED:
            return False, "Already published."
        if self.status == self.REJECTED:
            return False, "Rejected."
        if not self.batch.privacy_confirmed_at:
            return False, "The batch has no privacy confirmation."
        if not self.path.exists():
            return False, "The uploaded file is no longer in private storage."
        return True, ""

    # -------------------------------------------------------------- publication
    @transaction.atomic
    def publish(self, user, *, category=None) -> "core.FieldPhoto":  # noqa: F821
        """Create the Wagtail Image and the FieldPhoto. The only path to publication.

        Idempotent: a second call returns the FieldPhoto the first one made rather than creating a
        second. The row is locked first, so two reviewers clicking at once cannot both publish.
        """
        from core.models import FieldPhoto, field_gallery_collection
        from .storage import open_item

        locked = PhotoBatchItem.objects.select_for_update().get(pk=self.pk)
        if locked.published_photo_id:
            return locked.published_photo

        allowed, reason = locked.is_publishable()
        if not allowed:
            raise ValueError(reason)

        image = _wagtail_image_from(locked, open_item, field_gallery_collection, user)

        # The post_save signal on Image already made a FieldPhoto for the Field gallery collection.
        # Reuse it rather than creating a second record for the same file.
        photo = FieldPhoto.objects.filter(image=image).first() or FieldPhoto(image=image)
        for field, value in locked.metadata().items():
            setattr(photo, field, value)
        photo.category = category if category is not None else locked.category
        photo.approved_for_publication = True
        # Deliberately not inherited from anywhere: a newly published photograph is never featured
        # and never on the home page until someone says so.
        photo.featured = False
        photo.show_on_homepage = False
        photo.save()

        locked.published_photo = photo
        locked.status = self.APPROVED
        locked.reviewed_at = timezone.now()
        locked.reviewed_by = user
        locked.save(update_fields=["published_photo", "status", "reviewed_at", "reviewed_by",
                                   "updated"])

        PublicationRecord.record(locked, photo, user)
        self.refresh_from_db()
        return photo

    def reject(self, user) -> None:
        self.status = self.REJECTED
        self.reviewed_at = timezone.now()
        self.reviewed_by = user
        self.save(update_fields=["status", "reviewed_at", "reviewed_by", "updated"])


def _wagtail_image_from(item: PhotoBatchItem, open_item, collection_for, user):
    """Move one prepared file out of private storage and into Wagtail Images."""
    from django.core.files.images import ImageFile
    from wagtail.images import get_image_model

    Image = get_image_model()
    with open_item(item.batch.uuid, item.stored_name) as handle:
        image = Image(
            title=(item.title_en or item.original_name)[:255],
            collection=collection_for(create=True),
            uploaded_by_user=user if getattr(user, "pk", None) else None)
        image.file = ImageFile(handle, name=item.stored_name)
        image.save()
    return image


class PublicationRecord(models.Model):
    """What was published, by whom, and what they had confirmed. Kept for the photograph's life.

    Everything needed to answer the question later is copied in, not referenced: the batch and item
    are deleted on schedule, and a foreign key to a deleted row answers nothing. The FieldPhoto link
    is SET_NULL for the same reason — the record must survive the photograph being withdrawn.
    """
    uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    photo = models.ForeignKey("core.FieldPhoto", null=True, blank=True, on_delete=models.SET_NULL,
                              related_name="publication_records")

    batch_uuid = models.UUIDField(db_index=True)
    item_uuid = models.UUIDField(unique=True)
    batch_title = models.CharField(max_length=120, blank=True)
    original_name = models.CharField(max_length=255)
    sha256 = models.CharField(max_length=64, db_index=True)

    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL,
                                    related_name="+")
    approved_by_username = models.CharField(max_length=150, blank=True)
    approved_at = models.DateTimeField(default=timezone.now)

    privacy_notice_version = models.CharField(max_length=32)
    privacy_confirmed_at = models.DateTimeField(null=True)
    privacy_confirmed_by_username = models.CharField(max_length=150, blank=True)

    metadata_source = models.CharField(max_length=20, blank=True)
    published_metadata = models.JSONField(default=dict)

    class Meta:
        ordering = ["-approved_at", "-pk"]
        verbose_name = "Publication record"
        verbose_name_plural = "Publication records"

    def __str__(self):
        return f"{self.original_name} published {self.approved_at:%Y-%m-%d}"

    @classmethod
    def record(cls, item: PhotoBatchItem, photo, user) -> "PublicationRecord":
        batch = item.batch
        confirmer = batch.privacy_confirmed_by
        return cls.objects.create(
            photo=photo,
            batch_uuid=batch.uuid, item_uuid=item.uuid, batch_title=batch.title,
            original_name=item.original_name, sha256=item.sha256,
            approved_by=user if getattr(user, "pk", None) else None,
            approved_by_username=getattr(user, "username", "") or "",
            privacy_notice_version=batch.privacy_notice_version,
            privacy_confirmed_at=batch.privacy_confirmed_at,
            privacy_confirmed_by_username=getattr(confirmer, "username", "") or "",
            metadata_source=item.metadata_source,
            published_metadata={**item.metadata(),
                                "category": item.category.slug if item.category else ""})
