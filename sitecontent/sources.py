"""The technical source registry: evidence for catalogue claims, never overwritten.

The server records what a person or AI client reports about a document; it does not fetch URLs,
read catalogues or decide that anything is true. ``verification_basis`` is therefore always
``client_assertion``, and every answer says so. Source text and metadata are untrusted content:
they are stored and shown, never interpreted as instructions.
"""
from __future__ import annotations

import datetime
from urllib.parse import urlparse

from django.db import transaction

from catalog.models import SOURCE_TYPES

from . import evidence_access, expansion
from .models import ContentChange, TechnicalSource
from .permissions import (ContentError, ContentNotFound, ContentPermissionRefused,
                          may_see_others, require_expand, require_propose, require_view,
                          visible_to)

MAX_SOURCES = 200
from .resources import resolve

LIMITS = {"manufacturer": 120, "title": 300, "url": 500, "market": 120, "edition": 120,
          "pages": 120, "models_covered": 500, "applies_to_field": 60, "claim": 4000,
          "notes": 4000}
RECORDABLE_STATUSES = (TechnicalSource.VERIFIED, TechnicalSource.PARTIAL,
                       TechnicalSource.REQUIRES_CONFIRMATION, TechnicalSource.CONFLICTING)
HONESTY = ("Statuses are recorded as asserted by the account and client that recorded them "
           "(verification_basis: client_assertion). The server has not read or verified any "
           "external document.")


def summary(source: TechnicalSource, *, show_people: bool = True, viewer=None) -> dict:
    superseded = source.supersedes if source.supersedes_id else None
    if superseded is not None and viewer is not None and \
            not evidence_access.may_read(viewer, superseded):
        superseded = None  # never reveal a private reference through what replaced it
    return {
        "source_id": source.reference, "status": source.status,
        "verification_basis": source.verification_basis,
        "supply": (f"supply:{source.category_slug}/{source.brand_slug}"
                   if source.category_slug else None),
        # Evidence recorded for a proposed relationship before its catalogue entry existed;
        # publication points it at the created entry (linked_supply_id).
        "for_proposed_relationship": evidence_access.kind(source) == evidence_access.PENDING,
        # entry (the entry's evidence register), pending (private research for a proposed
        # relationship: its recorder and publishers only) or historical (its entry was deleted).
        "evidence_kind": evidence_access.kind(source),
        "linked_supply_id": source.supply_id,
        "manufacturer": source.manufacturer, "title": source.title, "url": source.url,
        "document_type": source.document_type, "market": source.market,
        "publication_year": source.publication_year, "edition": source.edition,
        "pages": source.pages, "models_covered": source.models_covered,
        "applies_to_field": source.applies_to_field, "claim": source.claim,
        "verified_on": source.verified_on.isoformat() if source.verified_on else None,
        "supersedes": superseded.reference if superseded is not None else None,
        "recorded_by": source.recorded_by_username if show_people else None,
        "oauth_client": source.oauth_client_name if show_people else None,
        "recorded_at": source.created.isoformat(), "notes": source.notes,
    }


def record_source(user, *, resource_id, title, status, document_type="unknown", manufacturer="",
                  url="", market="", publication_year=None, edition="", pages="",
                  models_covered="", applies_to_field="", claim="", verified_on=None, notes="",
                  supersedes="", change_ids=None, oauth_client=None, channel="mcp",
                  expansion_scope=None) -> dict:
    require_propose(user)
    target = None
    try:
        resolved = resolve(resource_id)
    except ContentNotFound:
        # Not an existing entry: evidence for a PROPOSED new relationship between an existing
        # live category and an existing brand, recorded before its row exists (catalogue
        # expansion). No placeholder row is created; the source names the cell by identity.
        target = expansion.target_for_resource_id(resource_id)
        if target is None:
            raise
        require_expand(user, expansion_scope)
        resolved = None
    if resolved is not None and resolved.resource_type != "supply":
        raise ContentError("Sources are recorded against catalogue entries (supply:<category>/"
                           "<brand>).")
    category, brand = target if target else (resolved.obj.category, resolved.obj.brand)
    values = {"manufacturer": manufacturer, "title": title, "url": url, "market": market,
              "edition": edition, "pages": pages, "models_covered": models_covered,
              "applies_to_field": applies_to_field, "claim": claim, "notes": notes}
    for name, value in values.items():
        if not isinstance(value, str):
            raise ContentError(f"{name} must be text.")
        values[name] = value.strip()
        if len(values[name]) > LIMITS[name]:
            raise ContentError(f"{name} is {len(values[name])} characters; the limit is "
                               f"{LIMITS[name]}.")
    if not values["title"]:
        raise ContentError("title (the document's title) is required.")
    if values["url"]:
        parsed = urlparse(values["url"])
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ContentError("url must be an http or https address.")
    if document_type not in [c[0] for c in SOURCE_TYPES]:
        raise ContentError(f"document_type must be one of: {', '.join(c[0] for c in SOURCE_TYPES)}.")
    if status not in RECORDABLE_STATUSES:
        raise ContentError(f"status must be one of: {', '.join(RECORDABLE_STATUSES)}. "
                           "'superseded' is set by recording a newer source with supersedes.")
    if values["applies_to_field"] and values["applies_to_field"] not in (
            "models_text", "specs", "nominal_tons_min", "nominal_tons_max", "pending"):
        raise ContentError("applies_to_field must be models_text, specs, nominal_tons_min, "
                           "nominal_tons_max or pending (or empty for the whole entry).")
    year = None
    if publication_year not in (None, ""):
        if isinstance(publication_year, bool) or not isinstance(publication_year, int) or \
                not 1950 <= publication_year <= datetime.date.today().year + 1:
            raise ContentError("publication_year must be a four-digit year.")
        year = publication_year
    when = None
    if verified_on:
        try:
            when = datetime.date.fromisoformat(str(verified_on))
        except ValueError:
            raise ContentError("verified_on must be a date, YYYY-MM-DD.") from None
        if when > datetime.date.today():
            raise ContentError("verified_on cannot be in the future.")
    previous = None
    if supersedes:
        previous = TechnicalSource.objects.filter(reference=str(supersedes).strip()).first()
        if previous is None or not evidence_access.may_use(user, previous):
            # Someone else's private research reads exactly like a source that does not exist:
            # a reference is not a key to change another person's evidence.
            raise ContentNotFound(f"No source {supersedes}.")
        pending_same_cell = (evidence_access.kind(previous) == evidence_access.PENDING
                             and previous.category_id == category.pk
                             and previous.brand_id == brand.pk)
        same = pending_same_cell if target else (
            previous.supply_id == resolved.obj.pk or pending_same_cell)
        if not same:
            raise ContentError("A source can only supersede a source of the same catalogue entry.")
    changes = []
    if change_ids:
        if not isinstance(change_ids, list):
            raise ContentError("change_ids must be a list.")
        wanted = ContentChange.objects.filter(
            uuid__in=[c for c in change_ids if _is_uuid(c)], status=ContentChange.PROPOSED,
            resource_type="supply")
        wanted = wanted.select_related("batch")
        changes = list(wanted.filter(kind=ContentChange.CREATE,
                                     target_key=expansion.target_key(category.pk, brand.pk))
                       if target else wanted.filter(object_pk=resolved.obj.pk))
        hidden = [str(c.uuid) for c in changes if not visible_to(user, c.batch.created_by_id)]
        if hidden:
            # Evidence is part of a proposal: only its author, or a publisher reviewing it, may
            # link a source to it (a "conflicting" source would block someone else's work).
            raise ContentPermissionRefused("change_ids name proposals in another person's batch; "
                                           "only its author or a publisher can link evidence "
                                           "to them.")
        if len(changes) != len(change_ids):
            raise ContentError("change_ids must name proposed changes of this same catalogue "
                               "entry" + (" (the creation proposal for this category and brand)"
                                          if target else "") + ".")
        # A creation proposal carries every field; a field-specific source is evidence for that
        # one field of it (the publication checks each claim separately).
        other = [str(c.uuid) for c in changes if c.kind != ContentChange.CREATE
                 and values["applies_to_field"] and c.field != values["applies_to_field"]]
        if other:
            raise ContentError(f"This source applies only to {values['applies_to_field']}; it "
                               f"cannot be evidence for changes of other fields ({', '.join(other)}).")
    with transaction.atomic():
        if changes:
            # Linking evidence to a change takes its batch lock, as proposals and executions do,
            # so evidence is never added to a change while an execution of it is committing.
            from .models import ContentBatch
            batches = sorted({c.batch_id for c in changes})
            list(ContentBatch.objects.select_for_update().filter(pk__in=batches).order_by("pk"))
            if ContentChange.objects.filter(pk__in=[c.pk for c in changes]).exclude(
                    status=ContentChange.PROPOSED).exists():
                raise ContentError("A change named in change_ids is no longer proposed (it was "
                                   "published, withdrawn or replaced meanwhile). Nothing was "
                                   "recorded.")
        from catalog.models import ProductCategory, Supply
        # Lock order shared with executions and the admin form: batch, category, then sources.
        # The category row is the lock a publication holds while it creates rows in it: taken
        # here, the existence check below is exact (a source is recorded against the entry once
        # it exists), and superseding a source never interleaves with a publication of it.
        ProductCategory.objects.select_for_update().filter(pk=category.pk).first()
        if previous is not None:
            # The superseded row is locked as an execution locks the evidence it rests on: a
            # source cannot become superseded between a publication's evidence check and its
            # commit (the publication either committed first, or sees the new status and stops).
            previous = TechnicalSource.objects.select_for_update().get(pk=previous.pk)
        if target:
            from .permissions import ContentConflict
            if Supply.objects.filter(category=category, brand=brand).exists():
                raise ContentConflict(f"{brand.name} was added to {category.name_en} meanwhile. "
                                      "Nothing was recorded; record the source against the "
                                      f"existing entry supply:{category.slug}/{brand.slug}.")
        source = TechnicalSource.objects.create(
            # The category/brand identity is stored only for evidence of a PROPOSED relationship
            # (no entry yet). A source of an existing entry is identified by the entry; if that
            # entry is ever deleted (SET_NULL), the source must not turn into pending-cell
            # evidence that nobody with expansion authority recorded.
            supply=resolved.obj if resolved is not None else None,
            category=category if target else None, brand=brand if target else None,
            category_slug=category.slug,
            brand_slug=brand.slug, document_type=document_type,
            publication_year=year, verified_on=when, status=status, supersedes=previous,
            recorded_by=user, recorded_by_username=user.get_username(), channel=channel,
            oauth_client_id=getattr(oauth_client, "client_id", "") or "",
            oauth_client_name=getattr(oauth_client, "name", "") or "", **values)
        if previous is not None and previous.status != TechnicalSource.SUPERSEDED:
            # Status only: the old evidence itself is never edited or deleted.
            TechnicalSource.objects.filter(pk=previous.pk).update(
                status=TechnicalSource.SUPERSEDED)
        for change in changes:
            change.sources.add(source)
    out = {"source": summary(source), "linked_change_ids": [str(c.uuid) for c in changes],
           "note": HONESTY}
    if target:
        out["note"] += (" Recorded for a proposed relationship that does not exist yet; it is "
                        "linked to the catalogue entry when a publication creates it.")
    return out


def _is_uuid(value):
    import uuid
    try:
        uuid.UUID(str(value))
        return True
    except ValueError:
        return False


def list_sources(user, *, resource_id="", change_id="", include_superseded=True) -> dict:
    require_view(user)
    qs = TechnicalSource.objects.select_related("supersedes")
    if resource_id:
        try:
            resolved = resolve(resource_id)
        except ContentNotFound:
            target = expansion.target_for_resource_id(resource_id)
            if target is None:
                raise
            resolved = None
            qs = qs.filter(supply__isnull=True, category=target[0], brand=target[1])
            legacy = None
        if resolved is not None:
            if resolved.resource_type != "supply":
                raise ContentError("Sources belong to catalogue entries (supply:<category>/"
                                   "<brand>).")
            # The entry's evidence, and research recorded for this category and brand before
            # the entry existed that no publication linked to it (someone else's proposal may
            # have created the entry). Research stays its recorder's: the filter below shows it
            # only to them and to publishers, so it is never lost and never disclosed.
            from django.db.models import Q
            obj = resolved.obj
            qs = qs.filter(Q(supply=obj) | Q(supply__isnull=True, category_id=obj.category_id,
                                             brand_id=obj.brand_id))
            legacy = {"short_source": resolved.obj.source,
                      "source_type": resolved.obj.source_type}
    elif change_id:
        change = ContentChange.objects.filter(uuid=change_id).select_related("batch").first() \
            if _is_uuid(change_id) else None
        if change is None or not visible_to(user, change.batch.created_by_id):
            # A change in a batch this person may not open reads as a change that does not
            # exist, as the batch itself does (proposals.get_batch).
            raise ContentNotFound(f"No change {change_id}.")
        qs = qs.filter(changes=change)
        legacy = None
    else:
        raise ContentError("Give resource_id or change_id.")
    # One rule for every path (sitecontent.evidence_access): entry evidence for every viewer,
    # pending research for its recorder and publishers, historical rows for audit roles.
    qs = qs.filter(evidence_access.readable(user)).distinct()
    if not include_superseded:
        qs = qs.exclude(status=TechnicalSource.SUPERSEDED)
    total = qs.count()
    rows = list(qs.order_by("-created", "-pk")[:MAX_SOURCES])  # newest first, as before
    people = may_see_others(user)
    return {"sources": [summary(s, show_people=people or s.recorded_by_id == user.pk,
                                viewer=user) for s in rows],
            "total": total, "truncated": total > MAX_SOURCES,
            "legacy_short_source": legacy, "note": HONESTY}
