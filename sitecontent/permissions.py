"""Who may do what with Content MCP, and the feature flag.

Two layers, both required, neither implying the other:

1. **Content permissions** (``sitecontent.*_content``) say which part of the workflow an account
   takes part in: reading, proposing, publishing, restoring.
2. **Native permissions** say whether the account may change the actual resource: Wagtail's
   publish permission on a page, ``catalog.publish_productcategory`` on the catalogue,
   ``catalog.change_brand`` and ``core.change_contactnumbers`` for the non-revisioned data.

OAuth scopes are a third, separate limit on the *connection*: a scope never grants a permission
the account lacks, and a permission is never usable through a connection that lacks the scope.

Roles (groups managed by ``manage.py content_permissions``, dry-run by default):

* **Content viewers** -- read and audit.
* **Content editors** -- read, propose, record sources. Cannot publish or restore. This is the
  role for a dedicated AI content-editor account.
* **Content publishers** -- editors who may publish prepared changes, with the catalogue's native
  publish permission. Page, brand and working-hours publication also needs the native permission
  the admin already requires (page publish, ``catalog.change_brand``,
  ``core.change_contactnumbers``); the role deliberately does not hand those out, because they
  would also open contact numbers and every page to the admin forms. Restoring is a separate permission (``restore_content``) that this command
  does not grant: an administrator grants it to named people deliberately.
"""
from __future__ import annotations

from dataclasses import dataclass

from django.conf import settings

VIEW = "sitecontent.view_content"
PROPOSE = "sitecontent.propose_content"
PUBLISH = "sitecontent.publish_content"
RESTORE = "sitecontent.restore_content"


class ContentError(Exception):
    """A refusal or validation failure, phrased for the person reading the conversation."""


class ContentDisabled(ContentError):
    pass


class ContentPermissionRefused(ContentError):
    pass


class ContentNotFound(ContentError):
    pass


class ContentConflict(ContentError):
    pass


def content_enabled() -> bool:
    return bool(getattr(settings, "OPAL_MCP_CONTENT_ENABLED", False))


def require_enabled():
    if not content_enabled():
        raise ContentDisabled(
            "Content management through MCP is switched off on this site "
            "(OPAL_MCP_CONTENT_ENABLED). Edit content in the Wagtail admin.")


def _has(user, perm) -> bool:
    return bool(user and user.is_active and user.has_perm(perm))


def may_view(user) -> bool:
    return _has(user, VIEW) or _has(user, PROPOSE) or _has(user, PUBLISH) or _has(user, RESTORE)


def may_propose(user) -> bool:
    return _has(user, PROPOSE)


def may_publish(user) -> bool:
    return _has(user, PUBLISH)


def may_restore(user) -> bool:
    return _has(user, RESTORE)


def may_see_others(user) -> bool:
    """Publishers review everyone's work, so they see every batch and operation with the names
    of the people and connections behind them. Viewers and editors see only their own."""
    return may_publish(user) or may_restore(user)


def visible_to(user, owner_id) -> bool:
    return may_see_others(user) or (user is not None and owner_id == user.pk)


def require(user, check, message):
    require_enabled()
    if not check(user):
        raise ContentPermissionRefused(message)


def require_view(user):
    require(user, may_view, "This account cannot read content through Content MCP. It needs the "
                            "'Content viewers' role (sitecontent.view_content).")


def require_propose(user):
    require(user, may_propose, "This account cannot prepare content changes. It needs the "
                               "'Content editors' role (sitecontent.propose_content).")


def require_publish(user):
    require(user, may_publish, "This account cannot publish content. It needs the 'Content "
                               "publishers' role (sitecontent.publish_content).")


def require_restore(user):
    require(user, may_restore, "This account cannot restore content. It needs the "
                               "sitecontent.restore_content permission, granted individually.")


def native_publish_allowed(user, boundary_obj) -> bool:
    """Whether the account may publish this boundary through Wagtail's own rules."""
    from catalog.models import Brand, ProductCategory
    from core.models import ContactNumbers
    from wagtail.models import Page

    if isinstance(boundary_obj, Page):
        return boundary_obj.permissions_for_user(user).can_publish()
    if isinstance(boundary_obj, ProductCategory):
        return user.has_perm("catalog.publish_productcategory")
    if isinstance(boundary_obj, Brand):
        return user.has_perm("catalog.change_brand")
    if isinstance(boundary_obj, ContactNumbers):
        return user.has_perm("core.change_contactnumbers")
    return False


# ---------------------------------------------------------------- roles
VIEWERS = "Content viewers"
EDITORS = "Content editors"
PUBLISHERS = "Content publishers"


@dataclass(frozen=True)
class Role:
    name: str
    model_permissions: tuple
    #: Wagtail page permissions on the site root page (cascading to its children).
    page_permissions: tuple
    description: str


ROLES = (
    # wagtailadmin.access_admin: the OAuth consent page lives under /admin/, so an account that
    # cannot sign in there cannot connect a client at all. It opens no editing form by itself.
    Role(VIEWERS, (("sitecontent", "view_content"), ("wagtailadmin", "access_admin")), (),
         "Reads and audits content through Content MCP."),
    Role(EDITORS, (("sitecontent", "view_content"), ("sitecontent", "propose_content"),
                   ("wagtailadmin", "access_admin")), (),
         "Reads, audits, prepares proposals and records sources. Cannot publish or restore."),
    Role(PUBLISHERS, (("sitecontent", "view_content"), ("sitecontent", "propose_content"),
                      ("sitecontent", "publish_content"),
                      ("catalog", "change_productcategory"), ("catalog", "publish_productcategory"),
                      ("wagtailadmin", "access_admin")),
         (),
         "Publishes prepared catalogue changes. Pages, brands and working hours additionally "
         "need the account's existing Wagtail page publish permission, catalog.change_brand or "
         "core.change_contactnumbers, which this role does not grant. Restoring needs "
         "restore_content, granted individually."),
)

#: Never granted by the command; listed so the omission reads as a decision.
NEVER_GRANTED = (("sitecontent", "restore_content"),)
