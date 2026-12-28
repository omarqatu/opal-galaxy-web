"""Who may see, link and supersede a technical source: the one evidence-access policy.

Every path that reads, lists, links or supersedes a source asks this module (record_source,
get_sources by resource_id or change_id, propose_changes / review_batch / add_supply source_ids,
batch and proposal summaries). There is no second copy of the rule.

A source is one of three kinds, decided by the row itself:

``entry``
    Pointed at an existing catalogue entry (``supply`` set). The entry's evidence register, as
    since Content MCP v1: every content viewer may read it (the people and connection behind it
    only for publishers, restorers and its own recorder), and anyone who may propose may cite it
    for, or supersede it with, evidence of that same entry. Unchanged by catalogue expansion.

``pending``
    Recorded for a PROPOSED relationship that does not exist yet (``supply`` empty, category and
    brand set): one person's private research. Only its recorder and content publishers (who
    review proposals) may read it, cite it or supersede it. Restoring permission alone does NOT
    give access: restoration never needs unpublished research. A pending source becomes an entry
    source only when a publication that it was explicitly linked to creates (or updates) that
    entry; research nobody linked stays pending and private, even after someone else's proposal
    created the entry, and its recorder can still find it there and reuse it.

``historical``
    Neither: the entry it pointed at was deleted in the Wagtail admin (``supply`` set to NULL;
    linked sources lose their pending identity when they are linked, so they never turn back
    into pending research). Kept for audit: readable by its recorder, publishers and restorers;
    never evidence for anything, and never superseded.

A source somebody may not see is reported exactly like a source that does not exist (same
message, same error class), so a reference is no way to learn that private research exists.
"""
from __future__ import annotations

from django.db.models import Q

from .permissions import may_publish, may_see_others

ENTRY, PENDING, HISTORICAL = "entry", "pending", "historical"


def kind(source) -> str:
    if source.supply_id is not None:
        return ENTRY
    if source.category_id is not None and source.brand_id is not None:
        return PENDING
    return HISTORICAL


def _own(user, source) -> bool:
    return user is not None and getattr(user, "pk", None) is not None and \
        source.recorded_by_id == user.pk


def may_review_pending(user) -> bool:
    """Publishers review proposals, so they may read and cite anyone's pending research."""
    return may_publish(user)


def may_read(user, source) -> bool:
    k = kind(source)
    if k == ENTRY:
        return True
    if k == PENDING:
        return _own(user, source) or may_review_pending(user)
    return _own(user, source) or may_see_others(user)


def may_use(user, source) -> bool:
    """May this person cite the source as evidence for a proposal, or supersede it?"""
    k = kind(source)
    if k == ENTRY:
        return True
    if k == PENDING:
        return _own(user, source) or may_review_pending(user)
    return False


def readable(user) -> Q:
    """The same rule as :func:`may_read`, as a query filter (no per-row Python check)."""
    entry = Q(supply__isnull=False)
    pending = Q(supply__isnull=True, category__isnull=False, brand__isnull=False)
    historical = Q(supply__isnull=True) & ~pending
    mine = Q(recorded_by=user) if getattr(user, "pk", None) is not None else Q(pk__in=[])
    q = entry
    q |= pending & (Q() if may_review_pending(user) else mine)
    q |= historical & (Q() if may_see_others(user) else mine)
    return q


def visible_references(user, sources) -> list[str]:
    return [s.reference for s in sources if may_read(user, s)]


def usable_sources(user, references):
    """The sources these references name that this person may cite. Returns (found, unknown):
    a reference to a source they may not use is in ``unknown``, exactly like one that does not
    exist, so the answer never reveals another person's private research."""
    from .models import TechnicalSource
    refs = [str(r).strip() for r in references]
    found = [s for s in TechnicalSource.objects.filter(reference__in=refs) if may_use(user, s)]
    unknown = sorted(set(refs) - {s.reference for s in found})
    return found, unknown
