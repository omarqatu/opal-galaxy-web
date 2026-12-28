"""Fixtures for catalogue-expansion tests.

Everything here is FICTIONAL TEST DATA: brands "Zbrand0..4", categories "TST Category n", models
"ZQ..." and capacities are invented for the tests and are not any manufacturer's real range.
"""
from __future__ import annotations

import base64
import hashlib
import secrets
from urllib.parse import parse_qs, urlencode, urlparse

from django.contrib.auth.models import Group, Permission, User
from django.test import override_settings
from wagtail.models import GroupPagePermission

from catalog.models import Brand
from sitecontent import expansion, operations, proposals, sources
from sitecontent.tests.base import ALL_CONTENT, BASE, ContentTestCase, perm

EXPANSION_ON = dict(OPAL_MCP_CATALOGUE_EXPANSION_ENABLED=True)
ALL_WITH_EXPAND = f"{ALL_CONTENT} content:expand"
EDITOR_PERMS = ["sitecontent.view_content", "sitecontent.propose_content",
                "wagtailadmin.access_admin"]
PUBLISHER_PERMS = EDITOR_PERMS + ["sitecontent.publish_content",
                                  "catalog.change_productcategory",
                                  "catalog.publish_productcategory", "catalog.change_brand",
                                  "core.change_contactnumbers"]
EXPAND = "sitecontent.expand_catalogue"


def make_user(name, perms=(), home=None):
    user = User.objects.create_user(name, password="x")
    for p in perms:
        user.user_permissions.add(perm(p))
    if home is not None:
        group, _ = Group.objects.get_or_create(name="Test page publishers")
        for codename in ("change_page", "publish_page"):
            GroupPagePermission.objects.get_or_create(
                group=group, page=home, permission=Permission.objects.get(
                    codename=codename, content_type__app_label="wagtailcore"))
        user.groups.add(group)
    return User.objects.get(pk=user.pk)


def entry(category, brand, tag="A", **extra):
    """A fictional, well-formed creation entry (TEST DATA)."""
    out = {"category": category, "brand": brand,
           "model_groups": [{"heading": "Inverter", "items": [f"ZQ-{tag}100", f"ZQ-{tag}101"]},
                            {"heading": "Indoor", "items": [f"ZQI-{tag}1"]}],
           "specification_rows": ["12,000 – 24,000 BTU/h (TEST)", "R32 · Inverter (TEST)"],
           "source": "TEST catalogue p.2", "source_type": "manufacturer_catalogue",
           "rationale": "TEST expansion"}
    out.update(extra)
    return out


class ExpansionMixin:
    """Helpers shared by TestCase and TransactionTestCase classes."""

    @classmethod
    def build_expansion(cls, target):
        target.zbrands = [Brand.objects.create(slug=f"zbrand{n}", name=f"Zbrand{n}",
                                               sort_order=10 + n) for n in range(5)]
        target.expander = make_user("expander", EDITOR_PERMS + [EXPAND])
        target.expander2 = make_user("expander2", EDITOR_PERMS + [EXPAND])
        target.xpublisher = make_user("xpublisher", PUBLISHER_PERMS + [EXPAND], home=target.home)
        target.xpublisher2 = make_user("xpublisher2", PUBLISHER_PERMS + [EXPAND],
                                       home=target.home)
        target.xrestorer = make_user("xrestorer", PUBLISHER_PERMS + [
            EXPAND, "sitecontent.restore_content"], home=target.home)

    def batch(self, user=None, client=None):
        return proposals.create_batch(user or self.xpublisher, title="TEST expansion",
                                      oauth_client=client or self.oauth_client)["batch_id"]

    def source(self, category, brand, status="verified", field="", user=None, change_ids=None,
               supersedes="", client=None):
        return sources.record_source(
            user or self.xpublisher, resource_id=f"supply:{category}/{brand}",
            title=f"TEST catalogue {category}/{brand}", status=status, applies_to_field=field,
            document_type="manufacturer_catalogue", change_ids=change_ids,
            supersedes=supersedes, oauth_client=client or self.oauth_client
        )["source"]["source_id"]

    def add(self, batch, *entries, user=None, client=None, scope=None):
        return expansion.add_supply(user or self.xpublisher, batch_id=batch,
                                    entries=list(entries),
                                    oauth_client=client or self.oauth_client,
                                    scope_granted=scope)

    def propose_creation(self, batch, category, brand, tag="A", user=None, evidence=True,
                         **extra):
        ids = [self.source(category, brand, user=user)] if evidence else []
        result = self.add(batch, entry(category, brand, tag, source_ids=ids, **extra),
                          user=user)
        row = result["results"][0]
        assert row["status"] in ("proposed", "replaced"), row
        return row["change_id"]

    def prepare(self, batch, user=None, client=None, **kwargs):
        return operations.prepare_publication(user or self.xpublisher, batch_id=batch,
                                              oauth_client=client or self.oauth_client, **kwargs)

    def execute(self, summary, user=None, client=None, kind="publish", **kwargs):
        return operations.execute(user or self.xpublisher, operation_id=summary["operation_id"],
                                  confirmation_reference_given=summary["confirmation_reference"],
                                  kind=kind, oauth_client=client or self.oauth_client, **kwargs)


@override_settings(**EXPANSION_ON)
class ExpansionTestCase(ExpansionMixin, ContentTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.build_expansion(cls)

    def consent_url(self, scope="gallery:read", client_name="Claude"):
        """A real authorisation request for a registered public client (as Claude registers)."""
        from django.urls import reverse
        from sitemcp.oauth import OAuthClient
        redirect_uri = ("https://claude.ai/api/mcp/auth_callback" if client_name == "Claude"
                        else "https://chatgpt.com/connector_platform_oauth_redirect")
        client = OAuthClient.objects.filter(name=f"{client_name} (expansion)").first()
        if client is None:
            client, _ = OAuthClient.register(name=f"{client_name} (expansion)",
                                             redirect_uris=[redirect_uri], public=True)
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        query = urlencode({"response_type": "code", "client_id": client.client_id,
                           "redirect_uri": redirect_uri, "code_challenge": challenge,
                           "code_challenge_method": "S256", "state": "exp",
                           "resource": f"{BASE}/mcp", "scope": scope})
        return reverse("sitemcp_oauth_authorize") + "?" + query, client, redirect_uri, verifier

    def connect(self, user, boxes, scope="gallery:read", client_name="Claude"):
        """Real consent + token exchange; returns (access token, granted scopes)."""
        url, client, redirect_uri, verifier = self.consent_url(scope, client_name)
        self.client.force_login(user)
        response = self.client.post(url, {"decision": "allow", **boxes})
        code = parse_qs(urlparse(response["Location"]).query)["code"][0]
        self.client.logout()
        token = self.client.post("/mcp/token/", {
            "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
            "client_id": client.client_id, "code_verifier": verifier,
            "resource": f"{BASE}/mcp"})
        assert token.status_code == 200, token.content
        data = token.json()
        return data["access_token"], data["scope"].split()

    def xtoken(self, user=None, scope=f"gallery:read gallery:write {ALL_WITH_EXPAND}",
               client=None):
        return self.token(user or self.xpublisher, scope=scope, client=client)
