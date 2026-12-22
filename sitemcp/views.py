"""The two pages a person uses: upload, and review.

Both live under Wagtail's admin URL space and require a signed-in user with gallery permissions.
The upload link carries a token as well, so a link that leaks is still useless to anyone who is not
signed in as its owner -- the token is a second factor on the link, not a substitute for the login.

Publication happens in exactly one place in this file: the ``approve`` and ``approve_selected``
branches of :func:`review`, both behind ``core.approve_fieldphoto``. There is no other path, and
no MCP tool reaches past this page.
"""
from __future__ import annotations

import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, models, transaction
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.models import GalleryCategory

from . import privacy, storage
from .models import MAX_ITEMS_PER_BATCH, PhotoBatch, PhotoBatchItem


def can_upload(user) -> bool:
    from wagtail.images.permissions import permission_policy as image_permissions
    return (user.has_perm("core.add_fieldphoto")
            and image_permissions.user_has_permission(user, "add"))


def can_approve(user) -> bool:
    return user.has_perm("core.approve_fieldphoto")


def _batch_for(request, batch_uuid, *, owner_only: bool = True) -> PhotoBatch:
    """The batch, if this user may see it. Someone else's batch is a 404, not a 403: whether a
    given batch exists is itself none of their business.

    Uploading is owner-only -- a batch is one person's working space. Reviewing is not: the person
    who photographs a site is often not the person allowed to approve publication, and requiring
    them to be the same would either block approvals or push people into sharing accounts.
    """
    batch = get_object_or_404(PhotoBatch, uuid=batch_uuid)
    if batch.owner_id == request.user.pk:
        return batch
    if not owner_only and can_approve(request.user):
        return batch
    raise Http404


# ---------------------------------------------------------------- upload
@login_required
def upload(request, batch_uuid):
    """The upload page: privacy notice first, then the files."""
    if not can_upload(request.user):
        raise PermissionDenied
    batch = _batch_for(request, batch_uuid)

    token = request.GET.get("t", "") or request.session.get(f"batch-token:{batch.uuid}", "")
    if not batch.token_matches(token):
        raise Http404
    # Remember it for the duration of the session so reloads and the upload POSTs do not need the
    # token back in the URL, where it would end up in browser history and in logs.
    request.session[f"batch-token:{batch.uuid}"] = token

    if request.method == "POST" and request.POST.get("action") == "confirm-privacy":
        if request.POST.get("confirm") != "yes":
            messages.error(request, "Tick the confirmation to continue.")
        else:
            batch.confirm_privacy(request.user)
            return redirect(reverse("sitemcp_upload", args=[batch.uuid]))

    return render(request, "sitemcp/upload.html", {
        "batch": batch,
        "notice": privacy.notice(batch.privacy_notice_version),
        "items": list(batch.items.all()),
        "max_items": MAX_ITEMS_PER_BATCH,
        "max_mb": storage.MAX_BYTES // (1024 * 1024),
        "expired": batch.upload_expired,
        "review_url": reverse("sitemcp_review", args=[batch.uuid]),
    })


@login_required
@require_POST
def upload_file(request, batch_uuid):
    """Receive one photograph. One request per file, so a failure is per-file and retryable."""
    if not can_upload(request.user):
        raise PermissionDenied
    batch = _batch_for(request, batch_uuid)
    if not batch.token_matches(request.session.get(f"batch-token:{batch.uuid}", "")):
        raise Http404

    allowed, reason = batch.upload_allowed(request.user)
    if not allowed:
        return JsonResponse({"ok": False, "error": reason}, status=409)

    uploaded = request.FILES.get("file")
    if not uploaded:
        return JsonResponse({"ok": False, "error": "No file was sent."}, status=400)

    try:
        prepared = storage.prepare(uploaded, batch.uuid)
    except ValidationError as problem:
        return JsonResponse({"ok": False, "error": "; ".join(problem.messages)}, status=400)

    try:
        with transaction.atomic():
            item = PhotoBatchItem.objects.create(
                batch=batch, original_name=storage.safe_name(uploaded.name),
                position=batch.items.count(), **prepared)
    except IntegrityError:
        # The unique constraint on (batch, sha256) caught an exact duplicate. The stored copy is
        # redundant, so remove it rather than leaving an orphan in private storage.
        storage.discard(batch.uuid, prepared["stored_name"])
        return JsonResponse({"ok": False, "duplicate": True,
                             "error": "This photograph is already in the batch."}, status=409)

    if batch.status == PhotoBatch.DRAFT:
        batch.status = PhotoBatch.UPLOADING
        batch.save(update_fields=["status", "updated"])

    return JsonResponse({"ok": True, "item": {"uuid": str(item.uuid), "name": item.original_name,
                                              "status": item.status}})


# ---------------------------------------------------------------- private file serving
@login_required
def item_file(request, batch_uuid, item_uuid):
    """Serve one pending photograph to the person reviewing it.

    This is the only way to read a file in private storage. It is not cached anywhere, because an
    unpublished photograph should not survive in a proxy after the batch is cleaned up.
    """
    if not (can_upload(request.user) or can_approve(request.user)):
        raise PermissionDenied
    batch = _batch_for(request, batch_uuid, owner_only=False)
    item = get_object_or_404(PhotoBatchItem, uuid=item_uuid, batch=batch)
    path = item.path
    if not path.exists():
        raise Http404
    response = FileResponse(open(path, "rb"), content_type=item.content_type or "image/jpeg")
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Disposition"] = f'inline; filename="{item.original_name}"'
    return response


# ---------------------------------------------------------------- review
@login_required
def review(request, batch_uuid):
    """Edit the suggestions, then approve or reject. The only place publication happens."""
    if not (can_upload(request.user) or can_approve(request.user)):
        raise PermissionDenied
    batch = _batch_for(request, batch_uuid, owner_only=False)

    if request.method == "POST":
        action = request.POST.get("action", "")
        selected = request.POST.getlist("selected")

        if action == "save":
            _save_metadata(request, batch)
            messages.success(request, "Changes saved.")
        elif action in ("approve", "approve_all"):
            if not can_approve(request.user):
                raise PermissionDenied
            _save_metadata(request, batch)
            targets = batch.items.filter(status__in=[PhotoBatchItem.READY, PhotoBatchItem.FAILED])
            if action == "approve":
                targets = targets.filter(uuid__in=selected)
            published, refused = _publish(request, targets)
            if published:
                messages.success(request, f"{published} photograph(s) published to the gallery.")
            for reason in refused:
                messages.error(request, reason)
        elif action == "reject":
            for item in batch.items.filter(uuid__in=selected):
                item.reject(request.user)
            messages.success(request, f"{len(selected)} photograph(s) rejected.")
        elif action == "remove":
            for item in batch.items.filter(uuid__in=selected).exclude(
                    status=PhotoBatchItem.APPROVED):
                storage.discard(batch.uuid, item.stored_name)
                item.delete()
            messages.success(request, "Removed from the batch.")
        elif action == "retry":
            batch.items.filter(uuid__in=selected, status=PhotoBatchItem.FAILED).update(
                status=PhotoBatchItem.PENDING, error="", attempts=0)
            messages.success(request, "Queued for another attempt.")
        elif action == "finish":
            batch.status = PhotoBatch.COMPLETED
            batch.completed_at = timezone.now()
            batch.save(update_fields=["status", "completed_at", "updated"])
            messages.success(request, "Batch closed.")
            return redirect(reverse("sitemcp_review", args=[batch.uuid]))

        batch.refresh_status()
        return redirect(reverse("sitemcp_review", args=[batch.uuid]))

    return render(request, "sitemcp/review.html", {
        "batch": batch,
        "items": list(batch.items.select_related("category", "published_photo")),
        "categories": list(GalleryCategory.objects.all().order_by("sort_order", "name_en")),
        "can_approve": can_approve(request.user),
        "counts": batch.counts(),
        "notice": privacy.notice(batch.privacy_notice_version),
    })


def _save_metadata(request, batch) -> None:
    """Apply the edits from the review form. Whatever a person typed wins over any suggestion."""
    categories = {str(c.pk): c for c in GalleryCategory.objects.all()}
    for item in batch.items.exclude(status=PhotoBatchItem.APPROVED):
        prefix = f"item-{item.uuid}-"
        if f"{prefix}present" not in request.POST:
            continue
        for name, limit in (("title_en", 120), ("title_ar", 120), ("alt_en", 200),
                            ("alt_ar", 200), ("caption_en", 200), ("caption_ar", 200)):
            setattr(item, name, request.POST.get(prefix + name, "").strip()[:limit])
        item.category = categories.get(request.POST.get(prefix + "category", ""))
        if item.status == PhotoBatchItem.FAILED and any(item.metadata().values()):
            # A person filled it in by hand; that is as good as a successful description.
            item.status = PhotoBatchItem.READY
            item.error = ""
            item.metadata_source = item.metadata_source or "manual"
        item.save()


def _publish(request, items) -> tuple[int, list[str]]:
    published, refused = 0, []
    for item in items:
        try:
            item.publish(request.user)
            published += 1
        except ValueError as problem:
            refused.append(f"{item.original_name}: {problem}")
    return published, refused


# ---------------------------------------------------------------- batch list and creation
@login_required
def batch_list(request):
    """The person's own batches. Never anyone else's."""
    if not can_upload(request.user):
        raise PermissionDenied
    batches = (PhotoBatch.objects.filter(owner=request.user)
               .annotate(item_count=models.Count("items"))[:50])
    return render(request, "sitemcp/batches.html", {"batches": batches})


@login_required
def new_batch(request):
    """Create a batch from the admin and go straight to its upload page."""
    if not can_upload(request.user):
        raise PermissionDenied
    if request.method != "POST":
        return render(request, "sitemcp/new_batch.html", {})
    batch, token = PhotoBatch.start(request.user, request.POST.get("title", ""))
    request.session[f"batch-token:{batch.uuid}"] = token
    return redirect(reverse("sitemcp_upload", args=[batch.uuid]))
