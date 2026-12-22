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

import re
import secrets
import uuid

from django.conf import settings
from django.db import models, transaction
from django.utils import timezone
from django.utils.translation import gettext as _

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


class BatchFull(Exception):
    """The batch already holds as many photographs as it may."""


class StaleEdit(Exception):
    """Someone changed this photograph since the caller last read it.

    Carries the version actually found, so a caller can re-read and retry against it rather than
    guess.
    """

    def __init__(self, message: str, current_version: str = ""):
        super().__init__(message)
        self.current_version = current_version


#: Distinguishes "do not touch the category" from "set the category to nothing".
_UNSET = object()


def _token() -> str:
    return secrets.token_urlsafe(32)


#: Arabic letters, plus the Arabic-Indic digits. Used to check that an "Arabic" field is actually
#: in Arabic rather than the English pasted across.
_ARABIC = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]")


def _has_arabic(value: str) -> bool:
    return bool(_ARABIC.search(value or ""))


class PhotoBatch(models.Model):
    """One upload session: a private place to put photographs while they are being prepared."""

    DRAFT = "draft"                # created, nothing uploaded yet
    UPLOADING = "uploading"        # at least one photograph received
    PROCESSING = "processing"      # metadata being generated
    REVIEW = "review"              # waiting for a person
    COMPLETED = "completed"        # the person finished with it
    CANCELLED = "cancelled"
    STATUSES = [(s, s) for s in (DRAFT, UPLOADING, PROCESSING, REVIEW, COMPLETED, CANCELLED)]
    #: While a batch is open it can be worked on. Once it is closed -- finished or abandoned --
    #: it is frozen: no upload, no edit, no retry, no rejection and above all no publication.
    #: Closing is the one irreversible thing a person can do to a batch, so it has to mean it.
    OPEN_STATUSES = (DRAFT, UPLOADING, PROCESSING, REVIEW)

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

    @property
    def is_open(self) -> bool:
        return self.status in self.OPEN_STATUSES

    @property
    def closed_reason(self) -> str:
        if self.status == self.COMPLETED:
            return _("This batch has been closed.")
        if self.status == self.CANCELLED:
            return _("This batch has been cancelled.")
        return ""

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
            return False, _("This upload link belongs to another user.")
        if not self.is_open:
            return False, self.closed_reason
        if self.upload_expired:
            return False, _("This upload link has expired.")
        if not self.privacy_confirmed_at:
            return False, _("The privacy confirmation has not been given.")
        if self.items.count() >= MAX_ITEMS_PER_BATCH:
            return False, _("A batch holds at most %(max)s photographs.") % {
                "max": MAX_ITEMS_PER_BATCH}
        return True, ""

    @transaction.atomic
    def accept_item(self, user, prepared: dict, *, original_name: str) -> "PhotoBatchItem":
        """Add one prepared photograph to this batch, under a lock.

        ``upload_allowed`` on its own counts and then inserts, and those are two steps: several
        uploads arriving together each read 49 and each insert, and the batch ends up over its
        limit. This takes the batch row first, so the count and the insert are one step as far as
        any other request is concerned.

        The lock is per batch, so it serialises one person's uploads and nobody else's. A browser
        sends these one at a time anyway.
        """
        locked = PhotoBatch.objects.select_for_update().get(pk=self.pk)
        allowed, reason = locked.upload_allowed(user)
        if not allowed:
            raise BatchFull(reason) if "at most" in reason else PermissionError(reason)
        item = PhotoBatchItem.objects.create(
            batch=locked, original_name=original_name,
            position=locked.items.count(), **prepared)
        if locked.status == self.DRAFT:
            locked.status = self.UPLOADING
            locked.save(update_fields=["status", "updated"])
        return item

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
        if not self.is_open:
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
    #: Exactly what a simulated provider wrote, field by field. A field still holding its
    #: placeholder has not been written by anyone, and placeholder text must never reach the
    #: website. Stored rather than recomputed so that changing the mock's wording later cannot
    #: silently turn old placeholders into "real" text.
    placeholder_values = models.JSONField(default=dict, blank=True, editable=False)
    #: When a person last edited the metadata. Background processing will not overwrite it after
    #: this is set: a suggestion is worth less than the sentence someone typed.
    human_edited_at = models.DateTimeField(null=True, blank=True, editable=False)

    # What the AI call cost, recorded per photograph so a month's spend can be answered from the
    # database rather than from a provider dashboard nobody has open. Written for failed calls
    # too: the money went out whether or not an answer came back.
    ai_model = models.CharField(max_length=60, blank=True, editable=False)
    ai_tokens_in = models.PositiveIntegerField(default=0, editable=False)
    ai_tokens_out = models.PositiveIntegerField(default=0, editable=False)
    ai_cost_usd = models.DecimalField(max_digits=10, decimal_places=6, null=True, blank=True,
                                      editable=False,
                                      help_text="Null when the model's price is not recorded")
    ai_seconds = models.FloatField(default=0.0, editable=False)
    ai_calls = models.PositiveSmallIntegerField(default=0, editable=False)
    #: Calls that reached Gemini but reported no usage. Their cost is unknown, not zero, so the
    #: figures above are a floor rather than a total whenever this is above zero.
    ai_calls_without_usage = models.PositiveSmallIntegerField(default=0, editable=False)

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

    # Captions are optional: a photograph can stand without one. A title and alt text in both
    # languages are not. Alt text is what a blind visitor gets instead of the photograph, and an
    # empty or placeholder alt attribute is worse than none -- it tells a screen reader the image
    # has been described when it has not.
    REQUIRED_FOR_PUBLICATION = ("title_en", "title_ar", "alt_en", "alt_ar")
    #: Optional to have, but not optional to fake. A caption is published verbatim under the
    #: photograph, so generated filler in one is as public as filler in a title -- it is only the
    #: *absence* of a caption that is acceptable, not a stand-in for one.
    OPTIONAL_FOR_PUBLICATION = ("caption_en", "caption_ar")
    MINIMUM_TITLE = 3
    MINIMUM_ALT = 10

    def is_placeholder(self, field: str) -> bool:
        """Whether this field still holds exactly what a simulated provider wrote."""
        written = self.placeholder_values.get(field)
        return bool(written) and (getattr(self, field, "") or "").strip() == written.strip()

    @property
    def has_placeholder_metadata(self) -> bool:
        return any(self.is_placeholder(f) for f in self.REQUIRED_FOR_PUBLICATION)

    @property
    def is_simulated(self) -> bool:
        """Whether the suggestions came from the mock provider rather than a real one."""
        return bool(self.placeholder_values)

    def metadata_problems(self) -> list[str]:
        """Everything that stops this photograph being published, in words a person can act on.

        Returned as a list rather than a first failure, so the review page can show someone
        everything they have to fix instead of one thing at a time.
        """
        problems = []
        labels = {"title_en": _("English title"), "title_ar": _("Arabic title"),
                  "alt_en": _("English alt text"), "alt_ar": _("Arabic alt text")}
        for field in self.REQUIRED_FOR_PUBLICATION:
            value = (getattr(self, field, "") or "").strip()
            label = labels[field]
            if not value:
                problems.append(_("%(field)s is empty.") % {"field": label})
                continue
            if self.is_placeholder(field):
                problems.append(_("%(field)s is still the generated placeholder.")
                                % {"field": label})
                continue
            minimum = self.MINIMUM_ALT if field.startswith("alt") else self.MINIMUM_TITLE
            if len(value) < minimum:
                problems.append(
                    _("%(field)s is too short to be a description "
                      "(%(length)s characters, at least %(minimum)s).")
                    % {"field": label, "length": len(value), "minimum": minimum})
                continue
            if field.endswith("_ar") and not _has_arabic(value):
                # Otherwise the English gets pasted into the Arabic field and the site ships
                # a page that claims to be bilingual and is not.
                problems.append(_("%(field)s contains no Arabic.") % {"field": label})

        optional_labels = {"caption_en": _("English caption"),
                           "caption_ar": _("Arabic caption")}
        for field in self.OPTIONAL_FOR_PUBLICATION:
            if self.is_placeholder(field):
                problems.append(
                    _("%(field)s is still the generated placeholder. Clear it or write a real "
                      "one; a caption is optional, but filler is not.")
                    % {"field": optional_labels[field]})
        return problems

    def publication_blockers(self) -> list[str]:
        """Every reason this item cannot be published right now: state, then content."""
        blockers = []
        if not self.batch.is_open:
            blockers.append(self.batch.closed_reason)
        if self.status == self.APPROVED:
            blockers.append(_("Already published."))
        elif self.status == self.REJECTED:
            blockers.append(_("Rejected."))
        elif self.status == self.PENDING:
            blockers.append(_("Still being described."))
        elif self.status == self.FAILED:
            # A failed description is not a failed photograph: writing the text by hand moves the
            # item to ready, and the save paths do that explicitly. Until then it is not
            # publishable, so that "ready" means the same thing wherever it is read.
            blockers.append(_("Description failed. Write the text and save it: the photograph "
                              "becomes ready once the text is complete."))
        elif self.status != self.READY:
            blockers.append(_("Only a photograph marked ready can be published."))
        if not self.batch.privacy_confirmed_at:
            blockers.append(_("The batch has no privacy confirmation."))
        if not self.stored_name or not self.path.exists():
            blockers.append(_("The uploaded file is no longer in private storage."))
        blockers.extend(self.metadata_problems())
        return blockers

    def is_publishable(self) -> tuple[bool, str]:
        blockers = self.publication_blockers()
        return (not blockers), (" ".join(blockers) if blockers else "")

    def record_ai_usage(self, usage: dict) -> None:
        """Add what a describe attempt cost.

        The provider hands back the total across every attempt it made, including ones whose
        answers were unusable, so this adds that total rather than counting calls itself. It
        stays cumulative because an item retried from the review page genuinely cost both runs.
        """
        if not usage:
            return
        from decimal import Decimal
        self.ai_model = (usage.get("model") or self.ai_model)[:60]
        self.ai_tokens_in += int(usage.get("tokens_in") or 0)
        self.ai_tokens_out += int(usage.get("tokens_out") or 0)
        self.ai_seconds = round(self.ai_seconds + float(usage.get("seconds") or 0.0), 3)
        self.ai_calls += int(usage.get("calls") or 1)
        self.ai_calls_without_usage += int(usage.get("calls_without_usage") or 0)
        cost = usage.get("cost_usd")
        if cost is not None:
            self.ai_cost_usd = (self.ai_cost_usd or Decimal("0")) + Decimal(str(cost))

    @property
    def ai_cost_is_complete(self) -> bool:
        """Whether the recorded cost is the whole bill, or only what could be read."""
        return self.ai_calls > 0 and self.ai_calls_without_usage == 0

    @classmethod
    @transaction.atomic
    def apply_edit(cls, item_pk: int, expected_version: str | None, changes: dict,
                   *, category=_UNSET, allow_statuses=None):
        """Write metadata to one item, checking its version under a lock.

        Reading the version and then writing it are two steps, and between them another reviewer
        or another MCP call can land. Doing both inside one transaction, against a locked row,
        is what makes "refuse if it changed" actually hold rather than merely usually hold.

        Returns the saved item, or raises StaleEdit naming the version it actually found.
        """
        locked = (cls.objects.select_for_update(of=("self",))
                  .select_related("batch", "category").get(pk=item_pk))
        if allow_statuses is not None and locked.status not in allow_statuses:
            raise StaleEdit(f"This photograph is now {locked.status}.", locked.fingerprint())
        if expected_version and expected_version != locked.fingerprint():
            raise StaleEdit(
                "This photograph was changed by someone else since you read it.",
                locked.fingerprint())

        before = locked.metadata()
        for name, value in changes.items():
            setattr(locked, name, value)
        if category is not _UNSET:
            locked.category = category
        if locked.metadata() != before or (category is not _UNSET
                                           and locked.category != before.get("category")):
            locked.mark_human_edited()
        if locked.status == cls.FAILED and not locked.metadata_problems():
            # Written by hand and complete: the explicit transition to ready. Nothing publishes
            # straight from failed.
            locked.status = cls.READY
            locked.error = ""
            locked.metadata_source = locked.metadata_source or "manual"
        locked.save()
        return locked

    def mark_human_edited(self) -> None:
        """A person has written this text. Background processing leaves it alone from now on."""
        self.human_edited_at = timezone.now()

    # -------------------------------------------------------------- publication
    def fingerprint(self) -> str:
        """A short hash of everything a reviewer would have looked at.

        Publication is confirmed against this, so a photograph whose text changed between the
        review page and the confirmation -- by another person, or by a background job -- is
        refused rather than published on the strength of a screen nobody saw.
        """
        import hashlib
        parts = [str(self.uuid), self.status, str(self.category_id or "")]
        parts += [(getattr(self, f) or "") for f in
                  ("title_en", "title_ar", "alt_en", "alt_ar", "caption_en", "caption_ar")]
        return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:32]

    @transaction.atomic
    def publish(self, user, *, category=None, expect_fingerprint=None) -> "core.FieldPhoto":  # noqa: F821
        """Create the Wagtail Image and the FieldPhoto. The only path to publication.

        Idempotent: a second call returns the FieldPhoto the first one made rather than creating a
        second. The row is locked first, so two reviewers clicking at once cannot both publish.
        """
        from core.models import FieldPhoto, field_gallery_collection
        from .storage import open_item

        # The batch first, then the item -- the same order accept_item takes them in, so the two
        # can never deadlock against each other. Locking the batch is what makes a cancellation
        # racing this call resolve one way or the other instead of both appearing to win.
        batch = PhotoBatch.objects.select_for_update().get(pk=self.batch_id)

        # Re-read under the lock, and re-check everything against *that* row rather than against
        # the copy this request started with. Between the review page rendering and this call, the
        # batch may have been cancelled, the item rejected, or the text emptied -- and the stale
        # copy in memory would still say it was fine.
        # of=("self",) locks the item row only. Without it, select_related("category") makes a
        # LEFT OUTER JOIN -- category is nullable -- and PostgreSQL refuses FOR UPDATE on the
        # nullable side of an outer join.
        locked = (PhotoBatchItem.objects.select_for_update(of=("self",))
                  .select_related("category").get(pk=self.pk))
        locked.batch = batch
        if locked.published_photo_id:
            return locked.published_photo

        allowed, reason = locked.is_publishable()
        if not allowed:
            raise ValueError(reason)
        if expect_fingerprint is not None and locked.fingerprint() != expect_fingerprint:
            raise ValueError(_(
                "This photograph changed after it was reviewed; look at it again before "
                "publishing."))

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
        """Mark as not for publication.

        A published photograph cannot be rejected. Rejecting it would not remove it from the site,
        so all it would achieve is a record that disagrees with what visitors can see -- and it
        would let a bulk action quietly rewrite the history of something already public.
        """
        if self.status == self.APPROVED:
            raise ValueError(_("This photograph has been published; withdraw it in the Field "
                               "gallery admin instead."))
        if not self.batch.is_open:
            raise ValueError(self.batch.closed_reason)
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
