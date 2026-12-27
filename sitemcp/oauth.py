"""OAuth 2.1 for the MCP endpoint: this server is both the resource server and the
authorization server.

The MCP specification allows the two to be the same entity, and here they should be. The accounts
that matter are already Wagtail's, the permissions that matter are already Django's, and putting an
external identity provider in between would mean maintaining a second copy of both.

What the specification requires of us, and where each lives:

* Protected Resource Metadata, RFC 9728, at ``/.well-known/oauth-protected-resource`` -- MUST.
* Authorization Server Metadata, RFC 8414, at ``/.well-known/oauth-authorization-server``, with an
  ``issuer`` identical to the one used to build that URL -- MUST.
* PKCE on every authorization, S256 only. ``plain`` is not offered.
* Resource Indicators, RFC 8707: clients MUST send ``resource``, and we MUST reject a token that
  was not issued for us. Both halves are here; the second is the one that matters.
* 401 with ``WWW-Authenticate: Bearer resource_metadata="..."`` so a client can find the metadata.
* Short-lived access tokens with refresh, and rotation of refresh tokens for public clients.

Dynamic Client Registration is supported because it is what lets Claude and ChatGPT connect
without anyone copying a client id by hand. Static clients are supported too, for the case where
someone would rather register one deliberately.

Tokens are stored hashed. A leaked database row is then not a working credential, which is the
same reason Django does not store passwords.
"""
from __future__ import annotations

import base64
import hashlib
import secrets
from urllib.parse import urlencode, urlparse

from django.conf import settings
from django.db import models
from django.utils import timezone

#: Access tokens are short. A client that needs longer uses its refresh token.
ACCESS_TOKEN_LIFETIME = timezone.timedelta(hours=1)
REFRESH_TOKEN_LIFETIME = timezone.timedelta(days=30)
AUTHORIZATION_CODE_LIFETIME = timezone.timedelta(minutes=5)

#: The scopes this server understands. They mirror the permissions, rather than inventing a second
#: vocabulary: holding a scope never grants more than the signed-in user already has.
SCOPES = {
    "gallery:read": "See your upload batches and their photographs",
    "gallery:write": "Create batches and edit photograph descriptions",
    "gallery:publish": "Publish reviewed photographs to the public gallery",
    "gallery:unpublish": "Remove published photographs from the public gallery",
    "albums:read": "See gallery albums, including drafts you may edit, and the photograph library",
    "albums:write": "Create and edit draft albums and arrange photographs in them",
    "albums:publish": "Publish albums, approving the photographs in them that you confirm",
    "albums:unpublish": "Take published albums off the website",
    "gallery:feed": "Show or hide approved photographs' own cards in the gallery feed",
    "content:read": "Read and audit website content (catalogue, pages, FAQ, working hours)",
    "content:write": "Prepare content change proposals and record technical sources",
    "content:publish": "Publish content changes you confirm in the conversation",
    "content:restore": "Restore content from a previous publication that you confirm",
    "content:expand": "Propose and publish new brand-category catalogue relationships you confirm",
    "offline_access": "Stay signed in",
}

#: What a client gets when it asks for nothing in particular. ``gallery:publish`` is deliberately
#: **not** here. Publication is the one capability with a consequence a visitor can see, so it has
#: to be asked for by name and consented to by name. Keeping it out of the default is also what
#: stops every token issued before this phase from quietly becoming a publishing token: those rows
#: hold the scope string they were granted, and no scope is ever added to a token after issue.
DEFAULT_SCOPES = "gallery:read gallery:write"

#: Every scope a client may request, default or not.
REQUESTABLE_SCOPES = ("gallery:read gallery:write gallery:publish gallery:unpublish "
                      "albums:read albums:write albums:publish albums:unpublish gallery:feed "
                      "content:read content:write content:publish content:restore content:expand")

#: Named once, because several places have to withhold exactly this one.
PUBLISH_SCOPE = "gallery:publish"

#: Removing photographs from the public gallery, and deliberately **not** part of
#: ``gallery:publish``. Somebody who ticked "publish photographs I approve in its conversation"
#: agreed to photographs going up; reading that as agreement to photographs coming down would be
#: widening a consent after the fact, without asking. So it is its own scope, its own tick box and
#: its own sentence on the consent page, and every token issued before this existed is incapable
#: of unpublishing and stays that way -- a token holds the scope string it was granted, and no
#: scope is ever added to a token after issue. Granting it means authorising the connector again.
UNPUBLISH_SCOPE = "gallery:unpublish"

#: Album management (P3). Four scopes, granted by three tick boxes, and none of them by default.
#:
#: Reading and editing drafts are one box because neither changes anything a visitor sees, and
#: a box that let an assistant see albums but not touch them would be a distinction nobody asked
#: for. They are still two scopes, so a client may ask for -- and a refresh may narrow to --
#: read alone. Publishing and unpublishing an album are a box each, for the same reason
#: ``gallery:unpublish`` is not part of ``gallery:publish``: agreeing to things going up is not
#: agreeing to things coming down. None of the four is ever added to an existing token.
ALBUMS_READ_SCOPE = "albums:read"
ALBUMS_WRITE_SCOPE = "albums:write"
ALBUMS_PUBLISH_SCOPE = "albums:publish"
ALBUMS_UNPUBLISH_SCOPE = "albums:unpublish"
ALBUM_SCOPES = (ALBUMS_READ_SCOPE, ALBUMS_WRITE_SCOPE, ALBUMS_PUBLISH_SCOPE,
                ALBUMS_UNPUBLISH_SCOPE)

#: Showing or hiding a photograph's own card in the gallery feed (``show_in_feed``). Its own
#: scope and its own tick box: neither publishing nor unpublishing photographs nor managing
#: albums ever implied it, so no existing token holds it or is given it.
FEED_SCOPE = "gallery:feed"

#: Content MCP (docs/content-mcp.md). Four scopes, none by default, none ever added to an
#: existing token, each granted only by a box the person ticks: reading and proposing share one
#: box (neither changes anything a visitor sees), publishing and restoring have a box each.
#: Holding a content scope grants no Django permission; the account's own roles still decide.
CONTENT_READ_SCOPE = "content:read"
CONTENT_WRITE_SCOPE = "content:write"
CONTENT_PUBLISH_SCOPE = "content:publish"
CONTENT_RESTORE_SCOPE = "content:restore"
#: Catalogue expansion: adding NEW brand x category relationships. Its own scope and its own
#: box: agreeing that an assistant may edit existing catalogue entries is not agreeing that it may
#: add commercial relationships, so no token issued before this existed holds it, and none is
#: ever widened to it. Useful only together with content:write (propose) or content:publish.
CONTENT_EXPAND_SCOPE = "content:expand"
CONTENT_SCOPES = (CONTENT_READ_SCOPE, CONTENT_WRITE_SCOPE, CONTENT_PUBLISH_SCOPE,
                  CONTENT_RESTORE_SCOPE, CONTENT_EXPAND_SCOPE)

#: The scopes the consent page withholds unless the person ticks their box.
CONSENT_ONLY_SCOPES = ((PUBLISH_SCOPE, UNPUBLISH_SCOPE) + ALBUM_SCOPES + (FEED_SCOPE,)
                       + CONTENT_SCOPES)


def issuer() -> str:
    """The issuer identifier. Must match the URL its metadata is served from, exactly."""
    base = (getattr(settings, "SITE_BASE_URL", "") or "").rstrip("/")
    return base


def canonical_resource() -> str:
    """The canonical URI of this MCP server, as clients must send in ``resource``.

    RFC 8707 wants no fragment, and the MCP specification prefers no trailing slash.
    """
    return f"{issuer()}/mcp"


def resource_matches(value: str) -> bool:
    """Whether a ``resource`` value names this server.

    Compared with a little tolerance for a trailing slash and for case in the host, because those
    differ without meaning anything different -- and with none at all for anything else, because
    accepting a token meant for another server is the failure this check exists to prevent.
    """
    if not value:
        return False
    if not issuer():
        # No issuer configured means no identity to check against: canonical_resource() would
        # degrade to "/mcp" and a token claiming that audience would sail through. Refusing
        # everything turns a deployment mistake into a visible 401 instead of a silent
        # acceptance of tokens meant for somewhere else.
        return False
    wanted, given = urlparse(canonical_resource()), urlparse(value)
    return (wanted.scheme == given.scheme.lower()
            and wanted.netloc.lower() == given.netloc.lower()
            and wanted.path.rstrip("/") == given.path.rstrip("/")
            and not given.fragment)


def hash_token(token: str) -> str:
    """A fast hash: these are 256-bit random strings, not passwords, so stretching buys nothing."""
    return hashlib.sha256(token.encode()).hexdigest()


def verify_challenge(verifier: str, challenge: str, method: str = "S256") -> bool:
    if method != "S256" or not verifier or not challenge:
        return False
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    expected = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return secrets.compare_digest(expected, challenge)


def normalise_scope(requested: str, *, allowed: str = DEFAULT_SCOPES) -> str:
    """Keep only scopes we understand, and only ones the client asked for."""
    wanted = [s for s in (requested or "").split() if s in SCOPES]
    permitted = set(allowed.split()) | {"offline_access"}
    return " ".join(s for s in wanted if s in permitted)


# ---------------------------------------------------------------- models
class OAuthClient(models.Model):
    """A registered client. Created by dynamic registration, or by hand for a static one."""

    client_id = models.CharField(max_length=64, unique=True, editable=False)
    client_secret_hash = models.CharField(max_length=128, blank=True, editable=False,
                                          help_text="Empty for a public client")
    name = models.CharField(max_length=120, blank=True)
    redirect_uris = models.JSONField(default=list)
    scope = models.CharField(max_length=500, default=DEFAULT_SCOPES)
    dynamically_registered = models.BooleanField(default=False)
    created = models.DateTimeField(default=timezone.now, editable=False)
    last_used = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-created"]
        verbose_name = "OAuth client"

    def __str__(self):
        return self.name or self.client_id

    @property
    def is_public(self) -> bool:
        return not self.client_secret_hash

    @classmethod
    def register(cls, *, name: str, redirect_uris: list[str], public: bool = True,
                 scope: str = DEFAULT_SCOPES, dynamic: bool = True) -> tuple["OAuthClient", str]:
        secret = "" if public else secrets.token_urlsafe(32)
        client = cls.objects.create(
            client_id=f"opal-{secrets.token_urlsafe(18)}",
            client_secret_hash=hash_token(secret) if secret else "",
            name=name[:120], redirect_uris=list(redirect_uris), scope=scope,
            dynamically_registered=dynamic)
        return client, secret

    def secret_matches(self, secret: str) -> bool:
        if self.is_public:
            return not secret
        return bool(secret) and secrets.compare_digest(self.client_secret_hash, hash_token(secret))

    def redirect_allowed(self, uri: str) -> bool:
        """Exact match only. Prefix matching is how redirect_uri becomes an open redirect."""
        return uri in self.redirect_uris


class AuthorizationCode(models.Model):
    """A one-time code, bound to a client, a user, a redirect, a PKCE challenge and a resource."""

    code_hash = models.CharField(max_length=128, unique=True, editable=False)
    client = models.ForeignKey(OAuthClient, on_delete=models.CASCADE, related_name="codes")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="+")
    redirect_uri = models.CharField(max_length=500)
    code_challenge = models.CharField(max_length=128)
    code_challenge_method = models.CharField(max_length=10, default="S256")
    scope = models.CharField(max_length=500, default=DEFAULT_SCOPES)
    resource = models.CharField(max_length=500, blank=True)
    expires = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True, editable=False)
    created = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ["-created"]

    @classmethod
    def issue(cls, *, client, user, redirect_uri, code_challenge, scope, resource,
              method="S256") -> tuple["AuthorizationCode", str]:
        code = secrets.token_urlsafe(32)
        record = cls.objects.create(
            code_hash=hash_token(code), client=client, user=user, redirect_uri=redirect_uri,
            code_challenge=code_challenge, code_challenge_method=method, scope=scope,
            resource=resource, expires=timezone.now() + AUTHORIZATION_CODE_LIFETIME)
        return record, code

    @property
    def expired(self) -> bool:
        return timezone.now() >= self.expires

    @property
    def spent(self) -> bool:
        return self.used_at is not None


class AccessToken(models.Model):
    """An issued token pair. Both halves hashed; the audience is recorded and checked on every use."""

    access_hash = models.CharField(max_length=128, unique=True, editable=False)
    refresh_hash = models.CharField(max_length=128, blank=True, db_index=True, editable=False)
    client = models.ForeignKey(OAuthClient, on_delete=models.CASCADE, related_name="tokens")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="mcp_tokens")
    scope = models.CharField(max_length=500, default=DEFAULT_SCOPES)
    #: Who this token was issued for. A token whose audience is not us is refused, always.
    audience = models.CharField(max_length=500)
    expires = models.DateTimeField()
    refresh_expires = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True, editable=False)
    created = models.DateTimeField(default=timezone.now, editable=False)
    last_used = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-created"]
        permissions = [
            # Its own permission rather than "can manage users": cutting an account's connectors
            # is a different act from editing accounts, and whoever is trusted with one is not
            # thereby trusted with the other.
            ("revoke_mcp_tokens", "Can revoke a user's MCP connections"),
        ]

    @classmethod
    def revoke_all_for(cls, user) -> int:
        """Cut every live MCP connection this account has; returns how many were cut.

        Both halves of each pair go at once. Revoking an access token alone would leave its
        refresh token able to mint another one a moment later, which is not revocation.
        """
        return cls.objects.filter(user=user, revoked_at__isnull=True).update(
            revoked_at=timezone.now())

    @classmethod
    def issue(cls, *, client, user, scope, audience, with_refresh=True) -> tuple["AccessToken",
                                                                                str, str]:
        access = secrets.token_urlsafe(32)
        refresh = secrets.token_urlsafe(32) if with_refresh else ""
        now = timezone.now()
        token = cls.objects.create(
            access_hash=hash_token(access),
            refresh_hash=hash_token(refresh) if refresh else "",
            client=client, user=user, scope=scope, audience=audience,
            expires=now + ACCESS_TOKEN_LIFETIME,
            refresh_expires=(now + REFRESH_TOKEN_LIFETIME) if refresh else None)
        return token, access, refresh

    @property
    def expired(self) -> bool:
        return timezone.now() >= self.expires

    @property
    def active(self) -> bool:
        return self.revoked_at is None and not self.expired

    def revoke(self) -> None:
        self.revoked_at = timezone.now()
        self.save(update_fields=["revoked_at"])

    def has_scope(self, scope: str) -> bool:
        return scope in self.scope.split()


def authenticate(authorization_header: str) -> tuple[AccessToken | None, str]:
    """Resolve a Bearer token, or say why not.

    Returns (token, error_code). The error code is the one that goes in WWW-Authenticate.
    """
    if not authorization_header:
        return None, "missing_token"
    parts = authorization_header.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None, "invalid_token"

    token = AccessToken.objects.filter(access_hash=hash_token(parts[1].strip())
                                       ).select_related("client", "user").first()
    if token is None:
        return None, "invalid_token"
    if not token.active:
        return None, "invalid_token"
    # The audience check. A token issued for another server is not a token for this one, however
    # valid it looks and whoever signed it.
    if not resource_matches(token.audience):
        return None, "invalid_token"
    if not token.user.is_active:
        return None, "invalid_token"
    return token, ""


def challenge_header(*, error: str = "", scope: str = "") -> str:
    """The WWW-Authenticate value, pointing a client at our metadata."""
    parts = [f'resource_metadata="{issuer()}/.well-known/oauth-protected-resource"']
    if error and error != "missing_token":
        parts.insert(0, f'error="{error}"')
    if scope:
        parts.append(f'scope="{scope}"')
    return "Bearer " + ", ".join(parts)


def redirect_with(uri: str, **parameters) -> str:
    joiner = "&" if "?" in uri else "?"
    return f"{uri}{joiner}{urlencode({k: v for k, v in parameters.items() if v})}"


def _revoke_on_deactivation(sender, instance, **kwargs):
    """Cut an account's MCP connections the moment it is deactivated.

    Without this, deactivation only hides the tokens: ``authenticate`` refuses them while the
    account is inactive, and the moment somebody ticks Active again every token that was issued
    before — up to thirty days of refresh — works again. Reactivating an account is not meant to
    be a way of restoring access that was taken away, so the tokens are cut rather than paused,
    and coming back means authorising again.

    Hooked to the user model rather than to the admin, so it holds whichever path deactivates
    the account. ``queryset.update(is_active=False)`` sends no signal and is the one way round
    it; the Revoke page is there for that.
    """
    if kwargs.get("raw") or getattr(instance, "is_active", True):
        return
    AccessToken.revoke_all_for(instance)


def _connect_deactivation_signal():
    from django.apps import apps as django_apps
    from django.conf import settings as django_settings
    from django.db.models.signals import post_save
    post_save.connect(
        _revoke_on_deactivation,
        sender=django_apps.get_model(django_settings.AUTH_USER_MODEL, require_ready=False),
        dispatch_uid="sitemcp-revoke-tokens-on-deactivation")
