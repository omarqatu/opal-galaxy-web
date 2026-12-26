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
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST
from wagtail.log_actions import log

from core.models import GalleryCategory

from . import i18n, privacy, storage
from .models import (MAX_ITEMS_PER_BATCH, BatchFull, PhotoBatch, PhotoBatchItem,
                     StaleEdit)


def can_upload(user) -> bool:
    """Whether this account may put photographs into a gallery batch.

    The same question the Wagtail upload button asks, and deliberately the same function:
    this was tightened here in PR #54 and the admin's copy was not, so for a while the two
    gave different answers to "may this account add a field photograph?".
    """
    from core.permissions import may_upload_field_photographs
    return may_upload_field_photographs(user)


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
    i18n.activate(request)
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

    # The uploader's own strings, translated server-side and handed to the script as data, so
    # the progress list speaks the same language as the page around it.
    strings = json.dumps({
        "waiting": _("waiting"),
        "uploaded": _("uploaded"),
        "failed": _("failed"),
        "network": _("network error - try again"),
        "retry": _("Retry"),
        "already": _("already uploaded"),
        "full": _("the batch is full"),
        "tally": _("%(done)s of %(max)s uploaded."),
    }, ensure_ascii=False)

    return render(request, "sitemcp/upload.html", {
        **i18n.context(request),
        "strings": strings,
        "batch": batch,
        "notice": privacy.notice(batch.privacy_notice_version),
        "items": list(batch.items.all()),
        "album": batch.album,
        "max_items": MAX_ITEMS_PER_BATCH,
        "max_mb": storage.MAX_BYTES // (1024 * 1024),
        "expired": batch.upload_expired,
        "review_url": reverse("sitemcp_review", args=[batch.uuid]),
    })


@login_required
@require_POST
def upload_file(request, batch_uuid):
    """Receive one photograph. One request per file, so a failure is per-file and retryable."""
    i18n.activate(request)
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

    # The file's place in the person's own selection, sent by the page, so that one retried
    # after a failure lands where they put it rather than at the end. Anything else is ignored
    # and the file goes at the end, as it always did.
    try:
        position = int(request.POST.get("position", ""))
    except (TypeError, ValueError):
        position = None

    try:
        item = batch.accept_item(request.user, prepared,
                                 original_name=storage.safe_name(uploaded.name),
                                 position=position)
    except IntegrityError:
        # The unique constraint on (batch, sha256) caught an exact duplicate -- including one that
        # arrived at the same moment as its twin. The stored copy is redundant, so remove it
        # rather than leaving an orphan in private storage.
        storage.discard(batch.uuid, prepared["stored_name"])
        existing = batch.items.filter(sha256=prepared.get("sha256")).first()
        if (batch.album_destination and existing is not None
                and existing.status != existing.REJECTED):
            # (A rejected copy is not "already uploaded": it will never be used.)
            # Uploading into an album, a retry after a lost answer is the usual reason for a
            # duplicate, and it is a success: the photograph is in the batch, once.
            return JsonResponse({"ok": True, "duplicate": True, "count": batch.items.count(),
                                 "item": {"uuid": str(existing.uuid),
                                          "name": existing.original_name,
                                          "status": existing.status}})
        return JsonResponse({"ok": False, "duplicate": True, "count": batch.items.count(),
                             "error": str(_("This photograph is already in the batch."))},
                            status=409)
    except (BatchFull, PermissionError) as refusal:
        storage.discard(batch.uuid, prepared["stored_name"])
        return JsonResponse({"ok": False, "error": str(refusal)}, status=409)

    return JsonResponse({"ok": True, "count": batch.items.count(),
                         "item": {"uuid": str(item.uuid), "name": item.original_name,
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
    i18n.activate(request)
    if not (can_upload(request.user) or can_approve(request.user)):
        raise PermissionDenied
    batch = _batch_for(request, batch_uuid, owner_only=False)

    if request.method == "POST":
        action = request.POST.get("action", "")
        selected = request.POST.getlist("selected")

        # One gate for every action that writes. A closed batch is frozen: finishing or
        # cancelling it is meant to be the end of it, and an action that slipped through
        # afterwards would publish, reject or delete something nobody expected to be live.
        if action != "finish" and not batch.is_open:
            messages.error(request, batch.closed_reason)
            return redirect(reverse("sitemcp_review", args=[batch.uuid]))

        if action == "save":
            stale = _save_metadata(request, batch)
            messages.success(request, _("Changes saved."))
            _report_stale(request, stale)

        elif action in ("approve", "approve_all"):
            if not can_approve(request.user):
                raise PermissionDenied
            stale = _save_metadata(request, batch)
            if stale:
                # Do not walk someone into a confirmation screen built from text this form did
                # not have. Send them back to look at what changed.
                _report_stale(request, stale)
                return redirect(reverse("sitemcp_review", args=[batch.uuid]))
            return _confirmation_page(request, batch, selected,
                                      everything=(action == "approve_all"))

        elif action == "approve_confirm":
            if not can_approve(request.user):
                raise PermissionDenied
            published, refused = _publish_confirmed(request, batch)
            if published:
                messages.success(request, _("%(count)d photograph(s) published to the gallery.")
                                 % {"count": published})
            for reason in refused:
                messages.error(request, reason)

        elif action == "reject":
            done = 0
            for item in batch.items.filter(uuid__in=selected):
                try:
                    item.reject(request.user)
                    done += 1
                except ValueError as problem:
                    messages.error(request, f"{item.original_name}: {problem}")
            messages.success(request, _("%(count)d photograph(s) rejected.") % {"count": done})

        elif action == "remove":
            # A published photograph is not removable from here: the file is already on the site,
            # and deleting the batch row would only destroy the record of how it got there.
            # Nor is one already placed in the photograph library: the library photograph is
            # made from it and the batch row is the record of where it came from.
            done_with = [PhotoBatchItem.APPROVED, PhotoBatchItem.PLACED]
            removable = batch.items.filter(uuid__in=selected).exclude(status__in=done_with)
            refused = batch.items.filter(uuid__in=selected, status__in=done_with).count()
            count = 0
            for item in removable:
                storage.discard(batch.uuid, item.stored_name)
                item.delete()
                count += 1
            messages.success(request, _("%(count)d photograph(s) removed from the batch.")
                             % {"count": count})
            if refused:
                messages.error(request, _("%(count)d published photograph(s) were left alone; "
                                          "withdraw them in the Field gallery admin.")
                               % {"count": refused})

        elif action == "retry":
            queued = batch.items.filter(uuid__in=selected, status=PhotoBatchItem.FAILED,
                                        human_edited_at__isnull=True).update(
                status=PhotoBatchItem.PENDING, error="", attempts=0)
            messages.success(request, _("%(count)d photograph(s) queued for another attempt.")
                             % {"count": queued})

        elif action == "finish":
            if batch.is_open:
                batch.status = PhotoBatch.COMPLETED
                batch.completed_at = timezone.now()
                batch.save(update_fields=["status", "completed_at", "updated"])
                messages.success(request, _("Batch closed."))
            else:
                messages.error(request, batch.closed_reason)
            return redirect(reverse("sitemcp_review", args=[batch.uuid]))

        batch.refresh_status()
        return redirect(reverse("sitemcp_review", args=[batch.uuid]))

    items = list(batch.items.select_related("category", "published_photo", "batch"))
    return render(request, "sitemcp/review.html", {
        **i18n.context(request),
        "batch": batch,
        "entries": [{"item": item, "blockers": item.publication_blockers(),
                     "version": item.fingerprint()}
                    for item in batch.items.select_related("category", "published_photo", "batch")],
        "items": items,
        "categories": list(GalleryCategory.objects.all().order_by("sort_order", "name_en")),
        "can_approve": can_approve(request.user),
        "counts": batch.counts(),
        "notice": privacy.notice(batch.privacy_notice_version),
    })


def _save_metadata(request, batch) -> list[str]:
    """Apply the edits from the review form. Whatever a person typed wins over any suggestion.

    Each row carries the fingerprint its fields had when the form was rendered. The check and the
    write happen together, under a lock on that row, so a reviewer who loads the page a moment
    before someone else saves cannot overwrite them -- the two steps being separate is exactly
    what would let that through.
    """
    if not batch.is_open:
        return []
    categories = {str(c.pk): c for c in GalleryCategory.objects.all()}
    stale = []
    for item in batch.items.exclude(
            status__in=[PhotoBatchItem.APPROVED, PhotoBatchItem.PLACED]).only(
            "pk", "uuid", "original_name"):
        prefix = f"item-{item.uuid}-"
        if f"{prefix}present" not in request.POST:
            continue
        changes = {name: request.POST.get(prefix + name, "").strip()[:limit]
                   for name, limit in (("title_en", 120), ("title_ar", 120), ("alt_en", 200),
                                       ("alt_ar", 200), ("caption_en", 200),
                                       ("caption_ar", 200))}
        try:
            PhotoBatchItem.apply_edit(
                item.pk, request.POST.get(f"{prefix}version", ""), changes,
                category=categories.get(request.POST.get(prefix + "category", "")))
        except StaleEdit:
            stale.append(item.original_name)
    return stale


def _report_stale(request, stale: list[str]) -> None:
    for name in stale:
        messages.error(request, _(
            "%(name)s was changed by someone else while this page was open, so your edits to it "
            "were not saved. Reload and look at it again.") % {"name": name})


def _confirmation_page(request, batch, selected, *, everything: bool):
    """Show exactly what is about to be published, and what is not, before anything happens.

    The chosen items are pinned here by uuid **and** by a fingerprint of their text. Confirming
    publishes those items as they were on this screen. A photograph that finished being described
    a second later is not swept in, and one whose text changed in the meantime is refused rather
    than published on the strength of a screen nobody read.
    """
    items = list(batch.items.select_related("category", "published_photo"))
    if not everything:
        chosen = {str(u) for u in selected}
        items = [i for i in items if str(i.uuid) in chosen]

    included, excluded = [], []
    for item in items:
        blockers = item.publication_blockers()
        (included if not blockers else excluded).append((item, blockers))

    if not included:
        if not items:
            messages.error(request, _("No photographs were selected."))
        else:
            messages.error(request, _("None of the selected photographs can be published yet."))
            for item, blockers in excluded[:10]:
                messages.error(request, f"{item.original_name}: {' '.join(blockers)}")
        return redirect(reverse("sitemcp_review", args=[batch.uuid]))

    return render(request, "sitemcp/confirm.html", {
        **i18n.context(request),
        "batch": batch,
        "included": [{"item": item, "fingerprint": item.fingerprint()} for item, _b in included],
        "excluded": [{"item": item, "reasons": blockers} for item, blockers in excluded],
        "included_count": len(included),
        "excluded_count": len(excluded),
    })


def _publish_confirmed(request, batch) -> tuple[int, list[str]]:
    """Publish exactly what the confirmation screen listed, and nothing else."""
    pinned = {}
    for pair in request.POST.getlist("confirmed"):
        # Not "_": that is the gettext alias in this module, and shadowing it here made the
        # error message below raise instead of being shown.
        item_uuid, _sep, fingerprint = pair.partition(":")
        if item_uuid and fingerprint:
            pinned[item_uuid] = fingerprint
    if not pinned:
        return 0, [str(_("Nothing was confirmed."))]

    published, refused = 0, []
    for item in batch.items.filter(uuid__in=list(pinned)).select_related("batch"):
        try:
            item.publish(request.user, expect_fingerprint=pinned[str(item.uuid)])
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
    return render(request, "sitemcp/batches.html",
                  {**i18n.context(request), "batches": batches})


@login_required
def new_batch(request):
    """Create a batch from the admin and go straight to its upload page."""
    if not can_upload(request.user):
        raise PermissionDenied
    if request.method != "POST":
        return render(request, "sitemcp/new_batch.html", i18n.context(request))
    batch, token = PhotoBatch.start(request.user, request.POST.get("title", ""))
    request.session[f"batch-token:{batch.uuid}"] = token
    return redirect(reverse("sitemcp_upload", args=[batch.uuid]))


# ---------------------------------------------------------------- MCP connections
def can_revoke_tokens(user) -> bool:
    """Who may cut another account's MCP connections.

    A dedicated permission rather than "can manage users": the two are different acts, and the
    person trusted to edit accounts is not thereby trusted to sever their connectors. Superusers
    pass as they pass everything.
    """
    return bool(user.is_superuser or user.has_perm("sitemcp.revoke_mcp_tokens"))


@login_required
def connections(request):
    """Every account with live MCP connections, and a way to cut them.

    Cutting is deliberately separate from deactivating the account: an account whose connector
    has gone somewhere it should not be should lose the connector, not the ability to work.
    """
    from django.contrib.auth import get_user_model

    from .oauth import AccessToken

    if not can_revoke_tokens(request.user):
        raise PermissionDenied
    i18n.activate(request)

    if request.method == "POST":
        if request.POST.get("action") != "revoke":
            raise Http404
        target = get_object_or_404(get_user_model(), pk=request.POST.get("user", ""))
        cut = AccessToken.revoke_all_for(target)
        # Written down because it is an act performed on somebody else's access, and the only
        # record of it would otherwise be the absence of rows.
        log(instance=target, action="sitemcp.revoke_tokens", user=request.user,
            data={"tokens_revoked": cut, "username": target.get_username()})
        messages.success(request, _("%(count)d connection(s) revoked for %(user)s. They must "
                                    "authorise again to reconnect.")
                         % {"count": cut, "user": target.get_username()})
        return redirect(reverse("sitemcp_connections"))

    live = (AccessToken.objects.filter(revoked_at__isnull=True, expires__gt=timezone.now())
            .select_related("user", "client").order_by("user__username", "-created"))
    by_user = {}
    for token in live:
        entry = by_user.setdefault(token.user, {"user": token.user, "tokens": 0, "clients": set(),
                                                "scopes": set(), "last_used": None})
        entry["tokens"] += 1
        entry["clients"].add(str(token.client))
        entry["scopes"].update(token.scope.split())
        if token.last_used and (entry["last_used"] is None
                                or token.last_used > entry["last_used"]):
            entry["last_used"] = token.last_used
    rows = sorted(by_user.values(), key=lambda e: e["user"].get_username())
    for row in rows:
        row["clients"] = sorted(row["clients"])
        row["scopes"] = sorted(row["scopes"])
    return render(request, "sitemcp/connections.html",
                  {**i18n.context(request), "rows": rows})
