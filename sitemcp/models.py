"""Upload batches, their photographs, and the durable record of what was published.

Three ideas hold this together:

* A batch is **private until a person approves it**. Originals live outside MEDIA_ROOT, no Wagtail
  Image exists for them, and nothing a visitor can reach knows they are there.
* **Only an explicit human approval publishes.** No tool, no signal and no background job creates an
  *approved* FieldPhoto. The approval path is one method, and it is the only caller. Since P3 one
  other method, ``PhotoBatchItem.place_in_library``, creates an **unapproved** one -- with no feed
  card -- so that an upload can be placed in a draft album; it publishes nothing, and that
  photograph is approved, if ever, by a publisher publishing its album.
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
from .oauth import (AccessToken, AuthorizationCode, OAuthClient,  # noqa: F401
                    _connect_deactivation_signal)

# Deactivating an account cuts its MCP connections. Connected here, where Django has finished
# loading this app's models, for the same reason core connects its image signal in models.py.
_connect_deactivation_signal()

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

    #: The album these photographs are for, when the batch was started for one (P3). Nothing
    #: happens to the album on upload: the photographs wait here, private, until they are
    #: described and placed. SET_NULL so that deleting an album in the admin leaves the batch
    #: and its uploads alone; the batch then simply has no destination.
    album = models.ForeignKey("core.GalleryAlbumPage", null=True, blank=True,
                              on_delete=models.SET_NULL, related_name="upload_batches",
                              editable=False)
    #: Set once, with ``album``, and never cleared: the person uploaded these photographs FOR AN
    #: ALBUM. ``album`` alone cannot say so for good -- it is SET_NULL, so deleting the album
    #: would turn the uploads back into an ordinary batch, publishable on their own with a card
    #: in the feed, which nobody asked for. Album uploads reach the site only through an album.
    album_destination = models.BooleanField(default=False, editable=False)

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
    def accept_item(self, user, prepared: dict, *, original_name: str,
                    position=None) -> "PhotoBatchItem":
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
        # A position the uploader chose -- the photograph's place in the person's own selection
        # -- is kept, so that a file which failed and was retried later is still where they put
        # it rather than at the end. Without one, arrival order, as it always was.
        if isinstance(position, int) and 0 <= position <= 10000:
            at = position
        else:
            at = locked.items.count()
        item = PhotoBatchItem.objects.create(
            batch=locked, original_name=original_name, position=at, **prepared)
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
    #: Made into an *unapproved* library photograph and placed in an album (P3). Not published:
    #: the photograph is approved, if ever, when its album is published, by somebody allowed to.
    PLACED = "placed"
    STATUSES = [(s, s) for s in (PENDING, READY, FAILED, APPROVED, REJECTED, PLACED)]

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

    # Proposed publication settings, named exactly as the FieldPhoto fields they feed. They are
    # proposals in the same sense the text is: nothing reads them until someone publishes, and a
    # photograph that is never published never has them applied anywhere. Both booleans default to
    # false, so a photograph published without anyone saying otherwise is neither featured nor on
    # the home page -- which is what the browser path has always done.
    featured = models.BooleanField(default=False)
    show_on_homepage = models.BooleanField(default=False)
    home_order = models.PositiveIntegerField(default=0)
    sort_order = models.IntegerField(null=True, blank=True)
    #: Exactly what a simulated provider wrote, field by field. A field still holding its
    #: placeholder has not been written by anyone, and placeholder text must never reach the
    #: website. Stored rather than recomputed so that changing the mock's wording later cannot
    #: silently turn old placeholders into "real" text.
    placeholder_values = models.JSONField(default=dict, blank=True, editable=False)
    #: When a person last edited the metadata. Background processing will not overwrite it after
    #: this is set: a suggestion is worth less than the sentence someone typed.
    human_edited_at = models.DateTimeField(null=True, blank=True, editable=False)

    published_photo = models.ForeignKey("core.FieldPhoto", null=True, blank=True,
                                        on_delete=models.SET_NULL, related_name="+", editable=False)
    #: Set in the same transaction as the album revision that first took this upload's photograph
    #: into the batch's album. Placing the rest of a batch later adds only uploads not yet taken
    #: in -- so a photograph an editor has since removed from the album does not come back.
    added_to_album = models.BooleanField(default=False, editable=False)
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

    #: The proposed publication settings, named as the FieldPhoto fields they are copied onto.
    PUBLICATION_SETTINGS = ("featured", "show_on_homepage", "home_order", "sort_order")

    def publication_settings(self) -> dict:
        return {field: getattr(self, field) for field in self.PUBLICATION_SETTINGS}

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
        """Every reason this item cannot be published ON ITS OWN right now.

        Standalone publication approves the photograph and gives it its own card in the gallery
        feed. An upload made for an album is never published that way, by any path -- the
        review page, ``opal_gallery_publish`` or this model: it is placed in the library
        unapproved and approved with its album. So on top of everything that blocks placement,
        an album upload is blocked here.
        """
        blockers = []
        if self.batch.album_destination and self.status not in (self.APPROVED, self.PLACED):
            blockers.append(_("Uploaded for an album: it is placed in its album and published "
                              "with it, never on its own in the gallery feed."))
        return blockers + self.placement_blockers()

    def placement_blockers(self) -> list[str]:
        """Every reason this item cannot become a library photograph: state, then content."""
        blockers = []
        if not self.batch.is_open:
            blockers.append(self.batch.closed_reason)
        if self.status == self.APPROVED:
            blockers.append(_("Already published."))
        elif self.status == self.PLACED:
            blockers.append(_("Already in the photograph library and placed in an album; it is "
                              "published with its album."))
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

        before_text, before_category = locked.metadata(), locked.category_id
        for name, value in changes.items():
            setattr(locked, name, value)
        if category is not _UNSET:
            locked.category = category
        # Only the text and the category count as "a person wrote this". Ticking "featured" is a
        # publication decision, not a sentence, and treating it as one would stop a failed
        # description ever being retried because somebody set a flag on it.
        if locked.metadata() != before_text or locked.category_id != before_category:
            locked.mark_human_edited()
        if locked._describing_itself_complete():
            # Written by hand and complete: the explicit transition to ready. Nothing publishes
            # straight from failed or straight from pending; the text has to be there first.
            locked.status = cls.READY
            locked.error = ""
            locked.metadata_source = locked.metadata_source or "manual"
        locked.save()
        return locked

    def mark_human_edited(self) -> None:
        """A person has written this text. Background processing leaves it alone from now on."""
        self.human_edited_at = timezone.now()

    def _describing_itself_complete(self) -> bool:
        """Whether this edit has just finished describing the photograph.

        ``failed`` means a provider could not describe it, and complete text written afterwards is
        the description -- that transition was always here.

        ``pending`` means a provider has not described it *yet*, and the same reasoning applies
        for the same reason: once the text is complete, the photograph is described, and by the
        better of the two authors. process_photo_batches already encodes exactly this -- it finds
        a queued item somebody has written and marks it ready rather than overwriting them -- but
        it only gets to say so when it next runs. Waiting for a scheduled job to agree that
        finished work is finished is what left a photograph unpublishable minutes after its text
        was complete.

        Only when a person has written it: a pending item is not described by someone ticking
        "featured" on metadata that arrived with it.
        """
        if self.metadata_problems():
            return False
        if self.status == self.FAILED:
            return True
        return self.status == self.PENDING and self.human_edited_at is not None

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
        # The proposed publication settings are part of what a reviewer saw, so changing one has
        # to invalidate a prepared approval exactly as changing a sentence does. A photograph that
        # was approved as "not on the home page" must not reach the home page because something
        # ticked a box between the summary and the confirmation.
        parts += [str(getattr(self, f)) for f in self.PUBLICATION_SETTINGS]
        return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:32]

    def content_fingerprint(self) -> str:
        """The identity of the *file*, as distinct from the text written about it.

        A prepared publication is bound to both: ``fingerprint`` catches an edit, this catches the
        bytes being swapped for other bytes.
        """
        return self.sha256

    @transaction.atomic
    def publish(self, user, *, category=None, expect_fingerprint=None,
                expect_sha256=None, audit=None) -> "core.FieldPhoto":  # noqa: F821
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
        if locked.status == self.PLACED:
            # Its photograph exists but was placed in an album unapproved: publishing this item
            # did not happen, and must not be reported as if it had. It is approved with its
            # album, or in the Field gallery admin.
            raise ValueError(_("Already in the photograph library and placed in an album; it is "
                               "published with its album."))
        if locked.published_photo_id:
            return locked.published_photo

        allowed, reason = locked.is_publishable()
        if not allowed:
            raise ValueError(reason)
        if expect_fingerprint is not None and locked.fingerprint() != expect_fingerprint:
            raise ValueError(_(
                "This photograph changed after it was reviewed; look at it again before "
                "publishing."))
        if expect_sha256 is not None and locked.sha256 != expect_sha256:
            # The text can be identical and the file different: the row was removed and a new
            # upload took its place. Binding to the bytes as well is what makes "these exact
            # photographs" mean the photographs and not merely the captions.
            raise ValueError(_(
                "The image file behind this photograph changed after it was reviewed."))

        # Taken before anything is changed: the fingerprint that was reviewed and confirmed. By
        # the time the record is written the status is "approved", which is part of the
        # fingerprint, so reading it then would store a value nobody ever saw.
        reviewed_fingerprint = locked.fingerprint()

        image = _wagtail_image_from(locked, open_item, field_gallery_collection, user)

        # The post_save signal on Image already made a FieldPhoto for the Field gallery collection.
        # Reuse it rather than creating a second record for the same file.
        photo = FieldPhoto.objects.filter(image=image).first() or FieldPhoto(image=image)
        for field, value in locked.metadata().items():
            setattr(photo, field, value)
        photo.category = category if category is not None else locked.category
        photo.approved_for_publication = True
        # Publishing through this path means "put it on the gallery", which since the feed flag
        # was split out of approval is two statements rather than one. Both are made explicitly.
        # It is a no-op for anything this path can reach -- a photograph the signal just made,
        # or one it made earlier, both carry the default -- and it stops a photograph that was
        # deliberately taken out of the feed being published to nowhere.
        photo.show_in_feed = True
        # Carried across from the item's *proposed* settings, which default to false. A photograph
        # published without anyone saying otherwise is still neither featured nor on the home page;
        # the difference from before is that somebody can now say otherwise, and whatever they said
        # is part of the fingerprint they confirmed.
        for field, value in locked.publication_settings().items():
            setattr(photo, field, value)
        photo.save()

        locked.published_photo = photo
        locked.status = self.APPROVED
        locked.reviewed_at = timezone.now()
        locked.reviewed_by = user
        locked.save(update_fields=["published_photo", "status", "reviewed_at", "reviewed_by",
                                   "updated"])

        PublicationRecord.record(locked, photo, user,
                                 audit={**(audit or {}),
                                        "metadata_fingerprint": reviewed_fingerprint})
        self.refresh_from_db()
        return photo

    @transaction.atomic
    def place_in_library(self, user, *, audit=None) -> "core.FieldPhoto":  # noqa: F821
        """Make this upload an **unapproved** library photograph, for an album. Idempotent.

        The same eligibility as publication -- an open batch, a privacy confirmation, the file
        still in private storage, complete bilingual text with no placeholder -- because the
        photograph this makes is the one a publisher will later be asked to approve, and it must
        not reach them half-described. What it deliberately does not do is approve anything:
        ``approved_for_publication`` stays false and ``show_in_feed`` is set false, exactly as
        the admin's upload into an album does, so the photograph has no public appearance at all
        until its album is published by somebody allowed to approve it.

        A second call returns the photograph the first one made -- which is what makes a retry
        after a lost response safe -- and the batch, then the item, are locked in the same order
        :meth:`publish` takes them, so the two can never deadlock or both win.
        """
        from core.models import FieldPhoto, field_gallery_collection
        from .storage import open_item

        batch = PhotoBatch.objects.select_for_update().get(pk=self.batch_id)
        locked = (PhotoBatchItem.objects.select_for_update(of=("self",))
                  .select_related("category").get(pk=self.pk))
        locked.batch = batch
        if locked.published_photo_id:
            return locked.published_photo
        blockers = locked.placement_blockers()
        if blockers:
            raise ValueError(" ".join(str(b) for b in blockers))

        image = _wagtail_image_from(locked, open_item, field_gallery_collection, user)
        photo = FieldPhoto.objects.filter(image=image).first() or FieldPhoto(image=image)
        for field, value in locked.metadata().items():
            setattr(photo, field, value)
        photo.category = locked.category
        photo.approved_for_publication = False
        photo.show_in_feed = False
        photo.featured = False
        photo.show_on_homepage = False
        photo.save()

        locked.published_photo = photo
        locked.status = self.PLACED
        locked.reviewed_at = timezone.now()
        locked.reviewed_by = user
        locked.save(update_fields=["published_photo", "status", "reviewed_at", "reviewed_by",
                                   "updated"])
        from wagtail.log_actions import log
        log(instance=photo, action="opal.photo.placed", user=user,
            data={**(audit or {}), "batch_id": str(batch.uuid), "item_id": str(locked.uuid),
                  "sha256": locked.sha256, "approved_for_publication": False,
                  "show_in_feed": False})
        self.refresh_from_db()
        return photo

    def reject(self, user) -> None:
        """Mark as not for publication.

        A published photograph cannot be rejected. Rejecting it would not remove it from the site,
        so all it would achieve is a record that disagrees with what visitors can see -- and it
        would let a bulk action quietly rewrite the history of something already public.
        """
        with transaction.atomic():
            # Batch, then item: the order publish() and place_in_library() lock in. Checked on
            # the locked row, not on the copy the review page loaded, so a placement or a
            # publication that committed meanwhile is seen.
            batch = PhotoBatch.objects.select_for_update().get(pk=self.batch_id)
            locked = PhotoBatchItem.objects.select_for_update(of=("self",)).get(pk=self.pk)
            if locked.status == self.APPROVED:
                raise ValueError(_("This photograph has been published; withdraw it in the "
                                   "Field gallery admin instead."))
            if locked.status == self.PLACED:
                raise ValueError(_("This photograph is already in the photograph library; "
                                   "remove it from its album instead."))
            if not batch.is_open:
                raise ValueError(batch.closed_reason)
            locked.status = self.REJECTED
            locked.reviewed_at = timezone.now()
            locked.reviewed_by = user
            locked.save(update_fields=["status", "reviewed_at", "reviewed_by", "updated"])
        self.status, self.reviewed_at, self.reviewed_by = (locked.status, locked.reviewed_at,
                                                            locked.reviewed_by)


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

    # ------------------------------------------------------------ how it was published
    BROWSER = "browser"
    MCP = "mcp"
    CHANNELS = [(BROWSER, "Browser review page"), (MCP, "MCP tool")]

    #: Which route published it. The browser confirmation screen and an MCP tool call are not the
    #: same kind of evidence, and a record that cannot tell them apart cannot answer the only
    #: question anyone will ever ask of it.
    channel = models.CharField(max_length=10, choices=CHANNELS, default=BROWSER)
    #: The OAuth client id for an MCP publication; empty for the browser.
    oauth_client_id = models.CharField(max_length=64, blank=True)
    oauth_client_name = models.CharField(max_length=120, blank=True)
    #: The prepared request this publication was executed from, if any.
    publication_request_uuid = models.UUIDField(null=True, blank=True, db_index=True)

    #: The FieldPhoto's primary key, copied rather than only referenced, so the record still names
    #: what it published after the photograph itself is deleted and ``photo`` goes null.
    photo_pk = models.PositiveIntegerField(null=True, blank=True)
    #: The fingerprint of the text and settings that were confirmed. ``sha256`` is the image's.
    metadata_fingerprint = models.CharField(max_length=64, blank=True)
    #: featured / show_on_homepage / home_order / sort_order as applied.
    publication_settings = models.JSONField(default=dict, blank=True)

    #: What the server actually observed, in its own words. Never "the user confirmed": the server
    #: did not see a user, it saw a tool call.
    approval_mechanism = models.CharField(max_length=60, blank=True)
    #: False for every MCP publication in this phase. A tool call carrying a request id is a
    #: model-generated invocation mediated by a client; it is not an attestation the server can
    #: verify, and recording it as one would make this table lie.
    independently_verified_approval = models.BooleanField(default=False)

    PUBLISHED = "published"
    OUTCOMES = [(PUBLISHED, "Published")]
    outcome = models.CharField(max_length=20, choices=OUTCOMES, default=PUBLISHED)

    class Meta:
        ordering = ["-approved_at", "-pk"]
        verbose_name = "Publication record"
        verbose_name_plural = "Publication records"

    def __str__(self):
        return f"{self.original_name} published {self.approved_at:%Y-%m-%d}"

    @classmethod
    def record(cls, item: PhotoBatchItem, photo, user, *, audit=None) -> "PublicationRecord":
        """Write the permanent record. ``audit`` carries whatever the caller knows about the route.

        The browser passes nothing and gets the honest defaults; the MCP path passes the client,
        the request and the mechanism it actually used.
        """
        audit = audit or {}
        batch = item.batch
        confirmer = batch.privacy_confirmed_by
        return cls.objects.create(
            photo=photo, photo_pk=photo.pk if photo else None,
            batch_uuid=batch.uuid, item_uuid=item.uuid, batch_title=batch.title,
            original_name=item.original_name, sha256=item.sha256,
            approved_by=user if getattr(user, "pk", None) else None,
            approved_by_username=getattr(user, "username", "") or "",
            privacy_notice_version=batch.privacy_notice_version,
            privacy_confirmed_at=batch.privacy_confirmed_at,
            privacy_confirmed_by_username=getattr(confirmer, "username", "") or "",
            metadata_source=item.metadata_source,
            published_metadata={**item.metadata(),
                                "category": item.category.slug if item.category else ""},
            metadata_fingerprint=audit.get("metadata_fingerprint") or item.fingerprint(),
            publication_settings=item.publication_settings(),
            channel=audit.get("channel", cls.BROWSER),
            oauth_client_id=audit.get("oauth_client_id", "") or "",
            oauth_client_name=audit.get("oauth_client_name", "") or "",
            publication_request_uuid=audit.get("publication_request_uuid"),
            approval_mechanism=audit.get(
                "approval_mechanism", "browser_confirmation_page_signed_in"),
            independently_verified_approval=bool(
                audit.get("independently_verified_approval",
                          audit.get("channel", cls.BROWSER) == cls.BROWSER)),
        )


class PublicationRequest(models.Model):
    """A prepared, short-lived, single-use intention to publish an exact set of photographs.

    It exists so that ``opal_gallery_publish`` can take one opaque id and nothing else. A tool that
    took a list of photographs and an ``approved=true`` flag would be a tool where the argument
    doing the authorising is written by the same model that chose the photographs; binding the two
    calls together means the second one cannot name anything the first one did not already list and
    a person did not already see summarised.

    Everything it binds to is copied in, not referenced: the item ids, the hash of each file, the
    fingerprint of each photograph's text and settings, and the privacy notice version in force.
    If any of those has moved by the time publish is called, the affected photograph is refused.
    """

    PENDING = "pending"
    CONSUMED = "consumed"
    CANCELLED = "cancelled"
    STATES = [(s, s) for s in (PENDING, CONSUMED, CANCELLED)]

    uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="publication_requests")
    batch = models.ForeignKey(PhotoBatch, on_delete=models.CASCADE,
                              related_name="publication_requests")
    oauth_client = models.ForeignKey("sitemcp.OAuthClient", null=True, blank=True,
                                     on_delete=models.SET_NULL, related_name="+")

    state = models.CharField(max_length=12, choices=STATES, default=PENDING)
    created = models.DateTimeField(default=timezone.now, editable=False)
    expires = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True, editable=False)

    #: One entry per included photograph: item_id, sha256, fingerprint, metadata, settings.
    included = models.JSONField(default=list)
    #: One entry per photograph that was asked for and left out, with its reasons.
    excluded = models.JSONField(default=list)
    privacy_notice_version = models.CharField(max_length=32, blank=True)
    #: The outcome of the single execution, stored so a retry replays it instead of republishing.
    result = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created", "-pk"]
        verbose_name = "Publication request"
        verbose_name_plural = "Publication requests"

    def __str__(self):
        return f"Publication request {self.uuid} ({self.state})"

    @property
    def expired(self) -> bool:
        return timezone.now() >= self.expires

    @property
    def item_uuids(self) -> list[str]:
        return [entry["item_id"] for entry in self.included]

    def usable(self) -> tuple[bool, str]:
        if self.state == self.CONSUMED:
            return False, _("This publication request has already been used.")
        if self.state == self.CANCELLED:
            return False, _("This publication request was cancelled.")
        if self.expired:
            return False, _("This publication request has expired. Prepare a new one.")
        return True, ""


class UnpublicationRequest(models.Model):
    """A prepared, short-lived, single-use intention to unpublish an exact set of photographs.

    A separate table from :class:`PublicationRequest`, not a flag on it, and deliberately so. The
    two operations must never be substitutable for one another: a publication request id handed to
    ``opal_gallery_unpublish`` has to fail because there is no such row to find, not because a
    column said the wrong word. Nothing can be mistyped into working.

    What it binds to is copied in, not referenced: the photograph ids and each photograph's
    fingerprint as it was summarised. If any of those has moved by the time execution is asked
    for, the whole request is refused and a fresh preparation is required -- an unpublication is
    one decision about one set of photographs, and honouring half of it would be answering a
    question nobody asked.
    """

    PENDING = "pending"
    CONSUMED = "consumed"
    CANCELLED = "cancelled"
    STATES = [(s, s) for s in (PENDING, CONSUMED, CANCELLED)]

    uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="unpublication_requests")
    oauth_client = models.ForeignKey("sitemcp.OAuthClient", null=True, blank=True,
                                     on_delete=models.SET_NULL, related_name="+")

    state = models.CharField(max_length=12, choices=STATES, default=PENDING)
    created = models.DateTimeField(default=timezone.now, editable=False)
    expires = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True, editable=False)

    #: One entry per included photograph: photo_id, titles, category, settings, fingerprint.
    included = models.JSONField(default=list)
    #: One entry per photograph that was asked for and left out, with its reasons.
    excluded = models.JSONField(default=list)
    #: The outcome of the single execution, stored so a retry replays it instead of running again.
    result = models.JSONField(default=dict, blank=True)
    #: What withdrawing this whole selection would do to the albums holding it: per album,
    #: whether it would be left empty and what it would then be fronted by. Bound here and
    #: re-checked at execution, because the photographs' own fingerprints cover what they
    #: are and say nothing about what removing them *together* would do.
    album_impact = models.CharField(max_length=2000, blank=True, default="")

    class Meta:
        ordering = ["-created", "-pk"]
        verbose_name = "Unpublication request"
        verbose_name_plural = "Unpublication requests"

    def __str__(self):
        return f"Unpublication request {self.uuid} ({self.state})"

    @property
    def expired(self) -> bool:
        return timezone.now() >= self.expires

    @property
    def photo_ids(self) -> list[int]:
        return [int(entry["photo_id"]) for entry in self.included]

    def usable(self) -> tuple[bool, str]:
        if self.state == self.CONSUMED:
            return False, _("This unpublication request has already been used.")
        if self.state == self.CANCELLED:
            return False, _("This unpublication request is no longer valid. Prepare a new one.")
        if self.expired:
            return False, _("This unpublication request has expired. Prepare a new one.")
        return True, ""


class UnpublicationRecord(models.Model):
    """What was removed from the public gallery, by whom, and what the server actually verified.

    Its own table, written only by the unpublication path. :class:`PublicationRecord` is never
    edited and never deleted by any of this: the history of a publication is not rewritten because
    the photograph later came down, and a record that said "published" one day and nothing the
    next would answer no question at all. Reading both tables together gives the photograph's
    whole story, which is the point of keeping them apart.

    Everything is copied in rather than referenced, for the same reason the publication record
    does it: the photograph itself may be deleted in the admin one day, and a foreign key to a
    deleted row answers nothing.

    **What this table does not cover.** Only the MCP path writes to it. Unticking "Approved for
    publication" in the Wagtail admin, or using the *Withdraw approval* bulk action, writes
    nothing here -- those go through Wagtail's own admin log, which is where an administrator
    looks for them. ``channel`` keeps a ``browser`` value all the same, so that a browser-side
    record can be added later without a migration that rewrites history; until something writes
    one, no absence from this table should be read as evidence that a photograph was not taken
    down by hand.
    """
    uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    photo = models.ForeignKey("core.FieldPhoto", null=True, blank=True, on_delete=models.SET_NULL,
                              related_name="unpublication_records")
    #: Copied, so the record still names what it removed after the photograph is gone.
    photo_pk = models.PositiveIntegerField(db_index=True)
    image_id = models.PositiveIntegerField(null=True, blank=True)

    title_en = models.CharField(max_length=120, blank=True)
    title_ar = models.CharField(max_length=120, blank=True)
    category_slug = models.CharField(max_length=60, blank=True)

    unpublished_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True,
                                       on_delete=models.SET_NULL, related_name="+")
    unpublished_by_username = models.CharField(max_length=150, blank=True)
    unpublished_at = models.DateTimeField(default=timezone.now, db_index=True)

    #: ``approved_for_publication`` before and after. Both stored: "it was published and now it is
    #: not" is the whole content of the record, and inferring half of it from the action name
    #: would make an already-unpublished photograph indistinguishable from one taken down.
    previous_approved_for_publication = models.BooleanField(default=True)
    new_approved_for_publication = models.BooleanField(default=False)
    #: featured / show_on_homepage / home_order / sort_order as they stood beforehand. They are
    #: not changed by unpublication; they are recorded so that restoring by hand in Wagtail can be
    #: checked against what was actually there.
    previous_publication_settings = models.JSONField(default=dict, blank=True)
    was_on_homepage = models.BooleanField(default=False)
    was_featured = models.BooleanField(default=False)

    #: The fingerprint the request was prepared against, and the one found at execution. Equal in
    #: every successful row; stored so the check is evidenced rather than merely asserted.
    prepared_fingerprint = models.CharField(max_length=64, blank=True)
    executed_fingerprint = models.CharField(max_length=64, blank=True)

    BROWSER = "browser"
    MCP = "mcp"
    CHANNELS = [(BROWSER, "Wagtail admin"), (MCP, "MCP tool")]
    channel = models.CharField(max_length=10, choices=CHANNELS, default=MCP)
    oauth_client_id = models.CharField(max_length=64, blank=True)
    oauth_client_name = models.CharField(max_length=120, blank=True)
    unpublication_request_uuid = models.UUIDField(null=True, blank=True, db_index=True)

    #: What the server observed, in its own words. Never "the user confirmed": the server did not
    #: see a user, it saw a tool call.
    approval_mechanism = models.CharField(max_length=60, blank=True)
    independently_verified_approval = models.BooleanField(default=False)

    UNPUBLISHED = "unpublished"
    ALREADY = "already_unpublished"
    OUTCOMES = [(UNPUBLISHED, "Unpublished"), (ALREADY, "Already unpublished")]
    outcome = models.CharField(max_length=24, choices=OUTCOMES, default=UNPUBLISHED)

    class Meta:
        ordering = ["-unpublished_at", "-pk"]
        verbose_name = "Unpublication record"
        verbose_name_plural = "Unpublication records"

    def __str__(self):
        return f"Photo {self.photo_pk} unpublished {self.unpublished_at:%Y-%m-%d}"

    @classmethod
    def record(cls, photo, user, *, previous: dict, audit=None, outcome: str = UNPUBLISHED,
               prepared_fingerprint: str = "", executed_fingerprint: str = "") -> "UnpublicationRecord":
        audit = audit or {}
        settings_before = previous.get("publication_settings") or {}
        return cls.objects.create(
            photo=photo, photo_pk=photo.pk, image_id=photo.image_id,
            title_en=photo.title_en or "", title_ar=photo.title_ar or "",
            category_slug=photo.category.slug if photo.category_id and photo.category else "",
            unpublished_by=user if getattr(user, "pk", None) else None,
            unpublished_by_username=getattr(user, "username", "") or "",
            previous_approved_for_publication=bool(previous.get("approved_for_publication", True)),
            new_approved_for_publication=False,
            previous_publication_settings=settings_before,
            was_on_homepage=bool(previous.get("visible_on_homepage", False)),
            was_featured=bool(settings_before.get("featured", False)),
            prepared_fingerprint=prepared_fingerprint,
            executed_fingerprint=executed_fingerprint,
            channel=audit.get("channel", cls.MCP),
            oauth_client_id=audit.get("oauth_client_id", "") or "",
            oauth_client_name=audit.get("oauth_client_name", "") or "",
            unpublication_request_uuid=audit.get("unpublication_request_uuid"),
            approval_mechanism=audit.get("approval_mechanism", ""),
            independently_verified_approval=bool(
                audit.get("independently_verified_approval", False)),
            outcome=outcome,
        )


class AlbumPublicationRequest(models.Model):
    """A prepared, short-lived, single-use intention to publish or unpublish one album.

    One table for the two album operations, with the operation **checked** rather than merely
    recorded: ``opal_gallery_publish_album`` refuses a request whose operation is not
    ``publish`` with the same words it uses for an id that does not exist, and the
    confirmation reference is derived from the operation as well as the id, so neither can be
    mistyped into the other. Photograph publication and unpublication keep their own tables;
    an album id is not a photograph id, and none of these rows can be used there either.

    What it binds to is copied in: the revision being published (or the live revision being
    taken down), the photographs to approve, and an ``impact`` hash over everything the person
    was told would happen -- the photographs, their state, the cover, which other albums and
    feed cards approval would expose, and the home page. Execution recomputes it under locks,
    and any difference refuses the whole request.
    """
    PUBLISH = "publish"
    UNPUBLISH = "unpublish"
    OPERATIONS = [(PUBLISH, "Publish album"), (UNPUBLISH, "Unpublish album")]

    PENDING = "pending"
    CONSUMED = "consumed"
    CANCELLED = "cancelled"
    STATES = [(s, s) for s in (PENDING, CONSUMED, CANCELLED)]

    uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    operation = models.CharField(max_length=12, choices=OPERATIONS)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="album_publication_requests")
    oauth_client = models.ForeignKey("sitemcp.OAuthClient", null=True, blank=True,
                                     on_delete=models.SET_NULL, related_name="+")
    #: SET_NULL, with the id copied beside it, so the request still names its album afterwards.
    album = models.ForeignKey("core.GalleryAlbumPage", null=True, blank=True,
                              on_delete=models.SET_NULL, related_name="+")
    album_pk = models.PositiveIntegerField(db_index=True)

    state = models.CharField(max_length=12, choices=STATES, default=PENDING)
    created = models.DateTimeField(default=timezone.now, editable=False)
    expires = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True, editable=False)

    #: The revision a publication would make live, or the live revision an unpublication
    #: takes down. Both ids, so that either moving is caught.
    revision_id = models.PositiveIntegerField(null=True, blank=True)
    live_revision_id = models.PositiveIntegerField(null=True, blank=True)
    #: Photographs the person agreed to approve as part of this publication.
    approve_photo_ids = models.JSONField(default=list, blank=True)
    #: A hash over every material effect the summary described.
    impact = models.CharField(max_length=64)
    #: The summary as it was shown, kept so the audit trail says what was agreed to.
    summary = models.JSONField(default=dict, blank=True)
    #: The outcome of the single execution, replayed on a retry.
    result = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created", "-pk"]
        verbose_name = "Album publication request"
        verbose_name_plural = "Album publication requests"

    def __str__(self):
        return f"Album {self.operation} request {self.uuid} ({self.state})"

    @property
    def expired(self) -> bool:
        return timezone.now() >= self.expires

    def usable(self) -> tuple[bool, str]:
        if self.state == self.CONSUMED:
            return False, _("This request has already been used.")
        if self.state == self.CANCELLED:
            return False, _("This request is no longer valid. Prepare a new one.")
        if self.expired:
            return False, _("This request has expired. Prepare a new one.")
        return True, ""


class AlbumCreationRequest(models.Model):
    """One client-chosen ``request_key`` per account, and the album it created. Durable.

    MCP album creation is retried whenever an answer is lost, and a retry must return the album
    the first call made, not a second one. The key is required, so every creation can be
    retried safely; the unique constraint makes "the first call wins" hold under simultaneous
    retries as well as sequential ones; and the parameters are fingerprinted, so the same key
    reused for a *different* album is refused as a conflict instead of silently returning an
    album the caller did not describe. Two albums with the same title are fine: they are two
    keys.

    The row outlives its album (``SET_NULL``): a key that created an album somebody has since
    deleted is still used up, and says so, rather than quietly creating a replacement.
    """

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="+")
    request_key = models.CharField(max_length=64)
    parameters = models.JSONField(default=dict)
    parameters_hash = models.CharField(max_length=64)
    album = models.ForeignKey("core.GalleryAlbumPage", null=True, blank=True,
                              on_delete=models.SET_NULL, related_name="+")
    album_pk = models.PositiveIntegerField()
    oauth_client = models.ForeignKey("sitemcp.OAuthClient", null=True, blank=True,
                                     on_delete=models.SET_NULL, related_name="+")
    created = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "request_key"],
                                               name="sitemcp_album_creation_key_once")]
        verbose_name = "Album creation request"

    def __str__(self):
        return f"{self.request_key} -> album {self.album_pk}"


class FeedVisibilityRequest(models.Model):
    """A prepared, short-lived, single-use intention to show or hide photographs' OWN cards in
    the gallery feed (``FieldPhoto.show_in_feed``), and nothing else.

    Same shape as an album publication request: the person is shown the complete effect, and
    execution happens only if nothing material has moved since -- each photograph's fingerprint
    (text, settings, file, ``updated``) and an ``impact`` hash over what the site would show.
    Approval, album membership, home page settings and every other placement are untouched.
    """

    SHOW = "show"
    HIDE = "hide"
    OPERATIONS = [(SHOW, "show"), (HIDE, "hide")]

    PENDING = "pending"
    CONSUMED = "consumed"
    CANCELLED = "cancelled"
    STATES = [(s, s) for s in (PENDING, CONSUMED, CANCELLED)]

    uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    operation = models.CharField(max_length=8, choices=OPERATIONS)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="+")
    oauth_client = models.ForeignKey("sitemcp.OAuthClient", null=True, blank=True,
                                     on_delete=models.SET_NULL, related_name="+")
    #: Every photograph named, in the order given; ``changing`` are those whose card moves.
    photo_ids = models.JSONField(default=list)
    changing = models.JSONField(default=list)
    #: ``{photo_id: fingerprint}`` as the summary was built.
    fingerprints = models.JSONField(default=dict)
    impact = models.CharField(max_length=64)
    state = models.CharField(max_length=12, choices=STATES, default=PENDING)
    created = models.DateTimeField(default=timezone.now, editable=False)
    expires = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True, editable=False)
    summary = models.JSONField(default=dict, blank=True)
    result = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created", "-pk"]
        verbose_name = "Feed visibility request"

    def __str__(self):
        return f"Feed {self.operation} request {self.uuid} ({self.state})"

    def usable(self) -> tuple[bool, str]:
        if self.state == self.CONSUMED:
            return False, _("This request has already been used.")
        if self.state == self.CANCELLED:
            return False, _("This request is no longer valid. Prepare a new one.")
        if timezone.now() >= self.expires:
            return False, _("This request has expired. Prepare a new one.")
        return True, ""
