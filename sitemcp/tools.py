"""The MCP tools.

Seven tools, which is the fewest that make the workflow work. Six were proposed; the seventh,
``opal_gallery_categories``, exists because the metadata rules forbid inventing a category and a
client cannot choose from a list it has never seen.

There is deliberately **no publishing tool**. Publication happens on the review page, signed in,
behind ``core.approve_fieldphoto``, and ``opal_gallery_review`` returns the link to that page. A
tool that published would let a model turn a sentence into a public photograph of a customer's
premises, and no amount of prompt wording makes that safe.

Every tool runs as the user the token belongs to. A tool never widens what that account can do: the
permission checks are the same functions the web pages use.
"""
from __future__ import annotations

from django.urls import reverse
from django.utils import timezone

from core.models import GalleryCategory

from . import oauth, privacy
from .models import (MAX_ITEMS_PER_BATCH, PhotoBatch, PhotoBatchItem, StaleEdit,
                     _UNSET)
from .views import can_approve, can_upload


class ToolError(Exception):
    """Something the caller did wrong, said in a way a person reading the chat can act on."""


def _absolute(path: str) -> str:
    return f"{oauth.issuer()}{path}"


def _require(condition, message):
    if not condition:
        raise ToolError(message)


def _batch_for(user, batch_id: str, *, owner_only: bool = True) -> PhotoBatch:
    batch = PhotoBatch.objects.filter(uuid=batch_id).first()
    # Same reasoning as the web pages: whether someone else's batch exists is not the caller's
    # business, so an unreachable batch reads as "not found" rather than "forbidden".
    _require(batch is not None, f"No batch {batch_id}.")
    if batch.owner_id != user.pk and not (not owner_only and can_approve(user)):
        raise ToolError(f"No batch {batch_id}.")
    return batch


def _item_summary(item: PhotoBatchItem) -> dict:
    return {
        "item_id": str(item.uuid),
        "file_name": item.original_name,
        "status": item.status,
        "error": item.error,
        "width": item.width,
        "height": item.height,
        "metadata_source": item.metadata_source,
        "simulated_suggestion": item.is_simulated,
        "has_placeholder_text": item.has_placeholder_metadata,
        "suggested": item.metadata(),
        "category": item.category.slug if item.category else "",
        "published": bool(item.published_photo_id),
        "publication_blockers": item.publication_blockers(),
        # Pass this back to opal_gallery_update_metadata to be told, rather than silently
        # overwrite, if someone changed the photograph in between.
        "version": item.fingerprint(),
    }


def _batch_summary(batch: PhotoBatch) -> dict:
    counts = batch.counts()
    return {
        "batch_id": str(batch.uuid),
        "title": batch.title,
        "status": batch.status,
        "counts": counts,
        "privacy_confirmed": bool(batch.privacy_confirmed_at),
        "privacy_notice_version": batch.privacy_notice_version,
        "upload_expires": batch.upload_expires.isoformat(),
        "upload_expired": batch.upload_expired,
        "review_url": _absolute(reverse("sitemcp_review", args=[batch.uuid])),
    }


# ---------------------------------------------------------------- tools
def create_batch(user, *, title: str = "", **_) -> dict:
    _require(can_upload(user),
             "This account cannot upload gallery photographs. It needs the 'add field photo' "
             "permission and permission to add images in Wagtail.")
    batch, token = PhotoBatch.start(user, title or "")
    url = _absolute(reverse("sitemcp_upload", args=[batch.uuid])) + f"?t={token}"
    text = privacy.as_dict()
    return {
        **_batch_summary(batch),
        "upload_url": url,
        "max_photographs": MAX_ITEMS_PER_BATCH,
        "privacy_notice": text,
        "next_step": (
            "Open the upload URL in a browser while signed in to the website. The page shows the "
            "privacy notice in English and Arabic and will not accept any photograph until the "
            "confirmation is ticked. Photographs are NOT checked automatically for faces, vehicle "
            "plates or personal information: they must be prepared before uploading."),
    }


def batch_status(user, *, batch_id: str, **_) -> dict:
    batch = _batch_for(user, batch_id, owner_only=False)
    summary = _batch_summary(batch)
    if not batch.privacy_confirmed_at:
        summary["blocked_on"] = ("The privacy confirmation has not been given, so no photograph "
                                 "can be uploaded yet.")
    return summary


def list_items(user, *, batch_id: str, status: str = "", **_) -> dict:
    batch = _batch_for(user, batch_id, owner_only=False)
    items = batch.items.select_related("category", "published_photo")
    if status:
        valid = {name for name, _ in PhotoBatchItem.STATUSES}
        _require(status in valid, f"Unknown status {status!r}. One of: {', '.join(sorted(valid))}.")
        items = items.filter(status=status)
    return {"batch_id": str(batch.uuid), "items": [_item_summary(i) for i in items]}


def update_metadata(user, *, batch_id: str, item_id: str, version: str = "", **fields) -> dict:
    """Edit the suggested text for one photograph. Editing is not approving.

    ``version`` is required. Without it a tool working from a stale read would overwrite whatever
    a reviewer typed in the browser a moment earlier, silently and with no way to notice; with it
    the caller is told, and told what the current version is, so it can re-read and decide.
    """
    batch = _batch_for(user, batch_id, owner_only=False)
    _require(can_upload(user) or can_approve(user), "This account cannot edit gallery metadata.")
    # The same gate the review page applies. A tool must not be the easy way round a rule the
    # browser enforces.
    _require(batch.is_open, batch.closed_reason)

    item = batch.items.filter(uuid=item_id).select_related("category").first()
    _require(item is not None, f"No photograph {item_id} in this batch.")
    _require(item.status != PhotoBatchItem.APPROVED,
             "This photograph has been published; edit it in the Field gallery admin instead.")
    _require(version,
             "version is required. Call opal_gallery_list_items, take this photograph's "
             "'version', and pass it back here. It is what stops two edits overwriting each "
             f"other; the current one is {item.fingerprint()}.")

    limits = {"title_en": 120, "title_ar": 120, "alt_en": 200, "alt_ar": 200,
              "caption_en": 200, "caption_ar": 200}
    changes = {}
    for name, limit in limits.items():
        if fields.get(name) is not None:
            changes[name] = str(fields[name]).strip()[:limit]

    category = _UNSET
    if fields.get("category") is not None:
        slug = str(fields["category"]).strip()
        if slug:
            category = GalleryCategory.objects.filter(slug=slug).first()
            _require(category is not None,
                     f"No gallery category {slug!r}. Use opal_gallery_categories to see them; "
                     "categories are created by Opal in the admin, not here.")
        else:
            category = None

    _require(changes or category is not _UNSET, "Nothing to change.")

    try:
        saved = PhotoBatchItem.apply_edit(item.pk, version, changes, category=category)
    except StaleEdit as clash:
        raise ToolError(
            f"{clash} The current version is {clash.current_version}. Call "
            "opal_gallery_list_items again and re-apply your edit to the text as it is now."
        ) from None

    return {"item": _item_summary(saved),
            "changed": sorted(list(changes) + ([] if category is _UNSET else ["category"])),
            "remaining_problems": saved.metadata_problems(),
            "note": "Saved as a suggestion. Nothing is published until a person approves it on "
                    "the review page."}


def review(user, *, batch_id: str, **_) -> dict:
    """Hand back the link to the one page where publication can happen."""
    batch = _batch_for(user, batch_id, owner_only=False)
    counts = batch.counts()
    publishable = sum(1 for item in batch.items.select_related("batch", "category")
                      if not item.publication_blockers())
    return {
        "batch_id": str(batch.uuid),
        "review_url": _absolute(reverse("sitemcp_review", args=[batch.uuid])),
        "counts": counts,
        "batch_open": batch.is_open,
        "ready_to_publish": publishable,
        "needing_attention": counts[PhotoBatchItem.READY] + counts[PhotoBatchItem.FAILED]
        - publishable,
        "caller_may_publish": can_approve(user),
        "instructions": (
            "Open the review URL signed in to the website. Each photograph can be edited, "
            "approved or rejected there, individually or in bulk. Publishing needs the "
            "'approve field photos' permission and happens only on that page: there is no tool "
            "that publishes. Look at every photograph first -- they have not been checked "
            "automatically for faces, vehicle plates or personal information."),
    }


def cancel_batch(user, *, batch_id: str, **_) -> dict:
    batch = _batch_for(user, batch_id)
    _require(batch.is_open, batch.closed_reason)
    published = batch.items.filter(status=PhotoBatchItem.APPROVED).count()
    batch.status = PhotoBatch.CANCELLED
    batch.completed_at = timezone.now()
    batch.save(update_fields=["status", "completed_at", "updated"])
    return {
        "batch_id": str(batch.uuid), "status": batch.status,
        "already_published": published,
        "note": ("Cancelled. Photographs that were already published stay in the gallery; "
                 "withdraw them in the Field gallery admin if that is not wanted. The uploaded "
                 "originals are removed by the scheduled cleanup."),
    }


def categories(user, **_) -> dict:
    rows = GalleryCategory.objects.all().order_by("sort_order", "name_en")
    return {
        "categories": [{"slug": c.slug, "name_en": c.name_en, "name_ar": c.name_ar} for c in rows],
        "note": "Only these may be used. New categories are created by Opal in the Wagtail admin.",
    }


# ---------------------------------------------------------------- registry
_STRING = {"type": "string"}

TOOLS = [
    {
        "name": "opal_gallery_create_batch",
        "title": "Start a photograph upload batch",
        "description": (
            "Create a private upload batch for the Opal Galaxy field gallery and return a secure, "
            "temporary upload URL. The person must open it in a browser, signed in to the "
            "website, and confirm the privacy notice before any photograph is accepted. "
            "Photographs are NOT inspected automatically for faces, vehicle plates or personal "
            f"information. Up to {MAX_ITEMS_PER_BATCH} photographs per batch."),
        "inputSchema": {"type": "object", "properties": {
            "title": {"type": "string",
                      "description": "Optional label, e.g. 'Jebel Ali rooftop, December'"}}},
        "annotations": {"title": "Start an upload batch", "readOnlyHint": False,
                        "destructiveHint": False, "idempotentHint": False},
        "handler": create_batch,
        "scope": "gallery:write",
    },
    {
        "name": "opal_gallery_batch_status",
        "title": "Check a batch",
        "description": "How a batch is getting on: how many photographs it holds, how many are "
                       "described, and whether anything is blocking it.",
        "inputSchema": {"type": "object", "properties": {"batch_id": _STRING},
                        "required": ["batch_id"]},
        "annotations": {"title": "Check a batch", "readOnlyHint": True},
        "handler": batch_status,
        "scope": "gallery:read",
    },
    {
        "name": "opal_gallery_list_items",
        "title": "List the photographs in a batch",
        "description": "Every photograph in a batch with its status and its suggested bilingual "
                       "metadata. Suggestions are drafts until a person reviews them.",
        "inputSchema": {"type": "object", "properties": {
            "batch_id": _STRING,
            "status": {"type": "string",
                       "enum": [name for name, _ in PhotoBatchItem.STATUSES]}},
            "required": ["batch_id"]},
        "annotations": {"title": "List photographs", "readOnlyHint": True},
        "handler": list_items,
        "scope": "gallery:read",
    },
    {
        "name": "opal_gallery_update_metadata",
        "title": "Edit a photograph's description",
        "description": (
            "Change the suggested English and Arabic text for one photograph, or its category. "
            "Editing is not approving: nothing reaches the website until a person approves it on "
            "the review page. Never state equipment brands, models, capacities, refrigerants, "
            "project locations or customer names."),
        "inputSchema": {"type": "object", "properties": {
            "batch_id": _STRING, "item_id": _STRING,
            "title_en": _STRING, "title_ar": _STRING,
            "alt_en": _STRING, "alt_ar": _STRING,
            "caption_en": _STRING, "caption_ar": _STRING,
            "category": {"type": "string",
                         "description": "A category slug from opal_gallery_categories"},
            "version": {"type": "string",
                        "description": "Required. The 'version' from opal_gallery_list_items. "
                                       "It is checked against the stored photograph so two "
                                       "edits cannot silently overwrite each other."}},
            "required": ["batch_id", "item_id", "version"]},
        "annotations": {"title": "Edit a description", "readOnlyHint": False,
                        "destructiveHint": False, "idempotentHint": True},
        "handler": update_metadata,
        "scope": "gallery:write",
    },
    {
        "name": "opal_gallery_review",
        "title": "Open the review page",
        "description": (
            "Return the link to the secure review page, where a person looks at each photograph "
            "and decides. Publication happens only there, and only with the 'approve field "
            "photos' permission. There is no tool that publishes."),
        "inputSchema": {"type": "object", "properties": {"batch_id": _STRING},
                        "required": ["batch_id"]},
        "annotations": {"title": "Open the review page", "readOnlyHint": True},
        "handler": review,
        "scope": "gallery:read",
    },
    {
        "name": "opal_gallery_cancel_batch",
        "title": "Cancel a batch",
        "description": "Abandon a batch. Photographs already published stay in the gallery; the "
                       "uploaded originals are removed by the scheduled cleanup.",
        "inputSchema": {"type": "object", "properties": {"batch_id": _STRING},
                        "required": ["batch_id"]},
        "annotations": {"title": "Cancel a batch", "readOnlyHint": False,
                        "destructiveHint": True, "idempotentHint": True},
        "handler": cancel_batch,
        "scope": "gallery:write",
    },
    {
        "name": "opal_gallery_categories",
        "title": "List the gallery categories",
        "description": "The gallery categories that exist. Only these may be used; new ones are "
                       "created by Opal in the Wagtail admin.",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"title": "List categories", "readOnlyHint": True},
        "handler": categories,
        "scope": "gallery:read",
    },
]

BY_NAME = {tool["name"]: tool for tool in TOOLS}


def public_listing() -> list[dict]:
    """The tools as the protocol describes them: no handler, no scope."""
    return [{k: v for k, v in tool.items() if k not in ("handler", "scope")} for tool in TOOLS]
