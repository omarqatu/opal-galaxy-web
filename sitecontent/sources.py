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

from .models import ContentChange, TechnicalSource
from .permissions import (ContentError, ContentNotFound, may_see_others, require_propose,
                          require_view)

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


def summary(source: TechnicalSource, *, show_people: bool = True) -> dict:
    return {
        "source_id": source.reference, "status": source.status,
        "verification_basis": source.verification_basis,
        "supply": (f"supply:{source.category_slug}/{source.brand_slug}"
                   if source.category_slug else None),
        "manufacturer": source.manufacturer, "title": source.title, "url": source.url,
        "document_type": source.document_type, "market": source.market,
        "publication_year": source.publication_year, "edition": source.edition,
        "pages": source.pages, "models_covered": source.models_covered,
        "applies_to_field": source.applies_to_field, "claim": source.claim,
        "verified_on": source.verified_on.isoformat() if source.verified_on else None,
        "supersedes": source.supersedes.reference if source.supersedes_id else None,
        "recorded_by": source.recorded_by_username if show_people else None,
        "oauth_client": source.oauth_client_name if show_people else None,
        "recorded_at": source.created.isoformat(), "notes": source.notes,
    }


def record_source(user, *, resource_id, title, status, document_type="unknown", manufacturer="",
                  url="", market="", publication_year=None, edition="", pages="",
                  models_covered="", applies_to_field="", claim="", verified_on=None, notes="",
                  supersedes="", change_ids=None, oauth_client=None, channel="mcp") -> dict:
    require_propose(user)
    resolved = resolve(resource_id)
    if resolved.resource_type != "supply":
        raise ContentError("Sources are recorded against catalogue entries (supply:<category>/"
                           "<brand>).")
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
        if previous is None:
            raise ContentNotFound(f"No source {supersedes}.")
        if previous.supply_id != resolved.obj.pk:
            raise ContentError("A source can only supersede a source of the same catalogue entry.")
    changes = []
    if change_ids:
        if not isinstance(change_ids, list):
            raise ContentError("change_ids must be a list.")
        changes = list(ContentChange.objects.filter(
            uuid__in=[c for c in change_ids if _is_uuid(c)], status=ContentChange.PROPOSED,
            resource_type="supply", object_pk=resolved.obj.pk))
        if len(changes) != len(change_ids):
            raise ContentError("change_ids must name proposed changes of this same catalogue "
                               "entry.")
        other = [str(c.uuid) for c in changes
                 if values["applies_to_field"] and c.field != values["applies_to_field"]]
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
        source = TechnicalSource.objects.create(
            supply=resolved.obj, category_slug=resolved.obj.category.slug,
            brand_slug=resolved.obj.brand.slug, document_type=document_type,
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
    return {"source": summary(source), "linked_change_ids": [str(c.uuid) for c in changes],
            "note": HONESTY}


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
        resolved = resolve(resource_id)
        if resolved.resource_type != "supply":
            raise ContentError("Sources belong to catalogue entries (supply:<category>/<brand>).")
        qs = qs.filter(supply=resolved.obj)
        legacy = {"short_source": resolved.obj.source, "source_type": resolved.obj.source_type}
    elif change_id:
        if not _is_uuid(change_id):
            raise ContentNotFound(f"No change {change_id}.")
        qs = qs.filter(changes__uuid=change_id)
        legacy = None
    else:
        raise ContentError("Give resource_id or change_id.")
    if not include_superseded:
        qs = qs.exclude(status=TechnicalSource.SUPERSEDED)
    total = qs.count()
    rows = list(qs[:MAX_SOURCES])
    people = may_see_others(user)
    return {"sources": [summary(s, show_people=people or s.recorded_by_id == user.pk)
                        for s in rows],
            "total": total, "truncated": total > MAX_SOURCES,
            "legacy_short_source": legacy, "note": HONESTY}
