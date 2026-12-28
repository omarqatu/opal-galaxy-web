"""The MCP surface: flag, scopes, roles, consent, old tokens, argument handling, instructions."""
from __future__ import annotations

import base64
import hashlib
import secrets
from io import StringIO
from urllib.parse import parse_qs, urlencode, urlparse

from django.contrib.auth.models import Group
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse

from sitecontent.models import ContentBatch, ContentChange
from sitecontent.permissions import NEVER_GRANTED, ROLES
from sitecontent.tests.base import ALL_CONTENT, BASE, ContentTestCase
from sitemcp import oauth, server, tools
from sitemcp.content_tools import CONTENT_TOOLS
from sitemcp.oauth import AccessToken, OAuthClient

CONTENT_NAMES = {t["name"] for t in CONTENT_TOOLS}
READ_TOOLS = {"opal_content_capabilities", "opal_content_list", "opal_content_get",
              "opal_content_get_catalogue", "opal_content_get_sources",
              "opal_content_get_history", "opal_content_validate", "opal_content_audit",
              "opal_content_catalogue_matrix"}
# Listed only with the catalogue expansion flag on (P4.1), which is off here.
EXPANSION_ONLY = {"opal_content_add_supply"}


class FlagTests(ContentTestCase):
    @override_settings(OPAL_MCP_CONTENT_ENABLED=False)
    def test_flag_off_hides_every_content_tool(self):
        listed = self.rpc("tools/list", access=self.token(self.publisher)).json()
        names = {t["name"] for t in listed["result"]["tools"]}
        self.assertFalse(names & CONTENT_NAMES)

    @override_settings(OPAL_MCP_CONTENT_ENABLED=False)
    def test_flag_off_refuses_a_direct_call(self):
        access = self.token(self.publisher)
        for name in ("opal_content_capabilities", "opal_content_list"):
            args = {"resource_type": "supply"} if name == "opal_content_list" else {}
            text = self.fails(access, name, **args)
            self.assertIn("switched off", text)

    @override_settings(OPAL_MCP_CONTENT_ENABLED=False)
    def test_flag_off_refuses_execution_of_an_operation_prepared_while_on(self):
        with self.settings(OPAL_MCP_CONTENT_ENABLED=True):
            access = self.token(self.publisher)
            batch = self.ok(access, "opal_content_create_batch", title="TEST")["batch_id"]
            self.ok(access, "opal_content_propose_changes", batch_id=batch, changes=[
                {"resource_id": "brand:testbrand0", "values": {"line_en": "New line"}}])
            summary = self.ok(access, "opal_content_prepare_publication", batch_id=batch)
        text = self.fails(access, "opal_content_publish", operation_id=summary["operation_id"],
                          confirmation_reference=summary["confirmation_reference"])
        self.assertIn("switched off", text)

    def test_flag_on_lists_the_tools_the_token_can_reach(self):
        listed = self.rpc("tools/list", access=self.token(self.publisher)).json()
        names = {t["name"] for t in listed["result"]["tools"]}
        self.assertEqual(names & CONTENT_NAMES, CONTENT_NAMES - EXPANSION_ONLY)
        read_only = self.rpc("tools/list", access=self.token(
            self.viewer, scope="gallery:read content:read")).json()
        names = {t["name"] for t in read_only["result"]["tools"]}
        self.assertEqual(names & CONTENT_NAMES, READ_TOOLS)

    def test_the_default_is_off(self):
        from django.conf import settings as live
        from opal import settings as module
        self.assertIn("OPAL_MCP_CONTENT_ENABLED", dir(module))
        with self.settings():
            del live.OPAL_MCP_CONTENT_ENABLED
            from sitecontent.permissions import content_enabled
            self.assertFalse(content_enabled())

    def test_instructions_mention_content_only_when_on(self):
        self.assertIn("opal_content_", server.instructions())
        with self.settings(OPAL_MCP_CONTENT_ENABLED=False):
            self.assertNotIn("opal_content_", server.instructions())


class ScopeTests(ContentTestCase):
    def test_an_existing_gallery_token_cannot_reach_content(self):
        access = self.token(self.publisher, scope="gallery:read gallery:write gallery:publish")
        response = self.call(access, "opal_content_capabilities")
        self.assertEqual(response.status_code, 403)
        self.assertIn("content:read", response.json()["error_description"])

    def test_each_scope_opens_only_its_own_tools(self):
        cases = {
            "content:read": ("opal_content_create_batch", {"title": "x"}, "content:write"),
            "content:read content:write": ("opal_content_prepare_publication",
                                           {"batch_id": "x"}, "content:publish"),
            "content:read content:write content:publish": (
                "opal_content_prepare_restoration", {"operation_id": "x"}, "content:restore"),
        }
        for scope, (name, args, needed) in cases.items():
            access = self.token(self.restorer, scope=f"gallery:read {scope}")
            response = self.call(access, name, **args)
            self.assertEqual(response.status_code, 403, (scope, name))
            self.assertIn(needed, response.json()["error_description"])

    def test_a_scope_never_grants_a_permission(self):
        # The account has no content role at all; every scope is on the token.
        access = self.token(self.nobody)
        self.assertIn("Content viewers", self.fails(access, "opal_content_capabilities"))
        self.assertIn("Content editors",
                      self.fails(access, "opal_content_create_batch", title="x"))

    def test_the_ai_editor_cannot_publish_even_with_the_scope(self):
        access = self.token(self.editor)
        batch = self.ok(access, "opal_content_create_batch", title="TEST")["batch_id"]
        self.ok(access, "opal_content_propose_changes", batch_id=batch, changes=[
            {"resource_id": "brand:testbrand0", "values": {"line_en": "Changed"}}])
        text = self.fails(access, "opal_content_prepare_publication", batch_id=batch)
        self.assertIn("Content publishers", text)
        self.assertEqual(ContentChange.objects.filter(status=ContentChange.PUBLISHED).count(), 0)

    def test_viewer_reads_but_cannot_propose(self):
        access = self.token(self.viewer)
        self.ok(access, "opal_content_list", resource_type="supply")
        self.assertIn("Content editors",
                      self.fails(access, "opal_content_create_batch", title="x"))
        self.assertEqual(ContentBatch.objects.count(), 0)

    def test_publisher_cannot_restore_without_the_permission(self):
        text = self.fails(self.token(self.publisher), "opal_content_prepare_restoration",
                          operation_id="00000000-0000-0000-0000-000000000000")
        self.assertIn("restore_content", text)

    def test_inactive_account_is_refused(self):
        access = self.token(self.publisher)
        self.publisher.is_active = False
        self.publisher.save()
        response = self.call(access, "opal_content_capabilities")
        # Either the token stops authenticating or the role check refuses; never a result.
        if response.status_code == 200:
            self.assertTrue(response.json()["result"]["isError"])
        else:
            self.assertIn(response.status_code, (401, 403))

    def test_content_scopes_are_consent_only(self):
        for scope in oauth.CONTENT_SCOPES:
            self.assertIn(scope, oauth.CONSENT_ONLY_SCOPES)
            self.assertNotIn(scope, oauth.DEFAULT_SCOPES.split())


class ArgumentTests(ContentTestCase):
    def test_unexpected_arguments_are_refused(self):
        text = self.fails(self.token(self.publisher), "opal_content_publish",
                          operation_id="x", confirmation_reference="y", skip_confirmation=True)
        self.assertIn("Unexpected argument", text)

    def test_no_tool_offers_a_confirmation_bypass(self):
        for tool in CONTENT_TOOLS:
            for name in tool["inputSchema"]["properties"]:
                self.assertNotIn("skip", name)
                self.assertNotIn("force", name)
                self.assertNotIn("bypass", name)
                self.assertNotIn("policy", name)

    def test_every_tool_is_hidden_unless_the_flag_and_has_annotations(self):
        for tool in CONTENT_TOOLS:
            self.assertIn("hidden_unless", tool)
            self.assertIn("annotations", tool)
            self.assertTrue(tool["scope"].startswith("content:"), tool["name"])
        destructive = {t["name"] for t in CONTENT_TOOLS if t["annotations"]["destructiveHint"]}
        self.assertEqual(destructive, {"opal_content_publish", "opal_content_restore"})

    def test_read_tools_are_marked_read_only(self):
        for tool in CONTENT_TOOLS:
            self.assertEqual(tool["annotations"]["readOnlyHint"], tool["name"] in READ_TOOLS,
                             tool["name"])

    def test_unknown_resource_ids_and_types(self):
        access = self.token(self.publisher)
        self.assertIn("Unknown", self.fails(access, "opal_content_get", resource_id="user:1"))
        self.assertTrue(self.fails(access, "opal_content_get", resource_id="supply:nope/nope"))
        self.assertTrue(self.fails(access, "opal_content_get", resource_id="faq:999999"))

    def test_privacy_page_is_not_reachable(self):
        text = self.fails(self.token(self.publisher), "opal_content_get",
                          resource_id=f"page:{self.privacy.pk}")
        self.assertTrue(text)

    def test_capabilities_expose_no_secrets(self):
        body = str(self.ok(self.token(self.publisher), "opal_content_capabilities"))
        for needle in ("SECRET_KEY", "DATABASE_URL", "password", "access_hash", "refresh"):
            self.assertNotIn(needle, body)


class ConsentTests(ContentTestCase):
    def setUp(self):
        self.redirect_uri = "https://claude.ai/api/mcp/auth_callback"
        self.public_client, _ = OAuthClient.register(
            name="Claude test", redirect_uris=[self.redirect_uri], public=True)
        self.verifier = secrets.token_urlsafe(48)
        self.challenge = base64.urlsafe_b64encode(
            hashlib.sha256(self.verifier.encode()).digest()).rstrip(b"=").decode()

    def query(self, scope):
        return urlencode({"response_type": "code", "client_id": self.public_client.client_id,
                          "redirect_uri": self.redirect_uri, "code_challenge": self.challenge,
                          "code_challenge_method": "S256", "state": "s",
                          "resource": f"{BASE}/mcp", "scope": scope})

    def grant(self, user, scope, **boxes):
        self.client.force_login(user)
        response = self.client.post(reverse("sitemcp_oauth_authorize") + "?" + self.query(scope),
                                    {"decision": "allow", **boxes})
        self.assertIn("code=", response.get("Location", ""), (response.status_code, response.get("Location"), response.content[:300]))
        code = parse_qs(urlparse(response["Location"]).query)["code"][0]
        exchanged = self.client.post("/mcp/token/", {
            "grant_type": "authorization_code", "code": code, "redirect_uri": self.redirect_uri,
            "client_id": self.public_client.client_id, "code_verifier": self.verifier,
            "resource": f"{BASE}/mcp"})
        self.assertEqual(exchanged.status_code, 200, exchanged.content)
        return exchanged.json()["scope"].split()

    def test_asking_for_content_scopes_without_ticking_grants_none(self):
        granted = self.grant(self.restorer, f"gallery:read {ALL_CONTENT}")
        self.assertFalse(set(granted) & set(oauth.CONTENT_SCOPES))

    def test_ticking_grants_only_what_the_role_allows(self):
        self.assertEqual(
            set(self.grant(self.viewer, "gallery:read", grant_content="yes",
                           grant_content_publish="yes", grant_content_restore="yes"))
            & set(oauth.CONTENT_SCOPES), {"content:read"})
        self.assertEqual(
            set(self.grant(self.editor, "gallery:read", grant_content="yes",
                           grant_content_publish="yes")) & set(oauth.CONTENT_SCOPES),
            {"content:read", "content:write"})
        self.assertEqual(
            set(self.grant(self.restorer, "gallery:read", grant_content="yes",
                           grant_content_publish="yes", grant_content_restore="yes"))
            & set(oauth.CONTENT_SCOPES), set(oauth.CONTENT_SCOPES) - {oauth.CONTENT_EXPAND_SCOPE})
        # content:expand needs its own box and the Catalogue expanders role (P4.1).

    def test_publish_needs_its_own_box(self):
        granted = self.grant(self.publisher, "gallery:read", grant_content="yes")
        self.assertNotIn("content:publish", granted)

    @override_settings(OPAL_MCP_CONTENT_ENABLED=False)
    def test_flag_off_offers_nothing(self):
        granted = self.grant(self.restorer, "gallery:read", grant_content="yes",
                             grant_content_publish="yes")
        self.assertFalse(set(granted) & set(oauth.CONTENT_SCOPES))

    def test_the_page_shows_the_boxes_only_to_role_holders(self):
        self.client.force_login(self.publisher)
        page = self.client.get(reverse("sitemcp_oauth_authorize") + "?" + self.query(
            "gallery:read")).content.decode()
        self.assertIn('name="grant_content"', page)
        self.assertIn('name="grant_content_publish"', page)
        self.assertNotIn('name="grant_content_restore"', page)
        from django.contrib.auth.models import User
        from sitecontent.tests.base import perm
        admin_only = User.objects.create_user("admin-only", password="x")
        admin_only.user_permissions.add(perm("wagtailadmin.access_admin"))
        self.client.force_login(admin_only)
        response = self.client.get(reverse("sitemcp_oauth_authorize") + "?" + self.query(
            "gallery:read"))
        self.assertEqual(response.status_code, 200)
        page = self.client.get(reverse("sitemcp_oauth_authorize") + "?" + self.query(
            "gallery:read")).content.decode()
        self.assertNotIn('name="grant_content"', page)

    def test_consent_does_not_change_django_permissions(self):
        before = set(self.editor.get_all_permissions())
        self.grant(self.editor, "gallery:read", grant_content="yes", grant_content_publish="yes")
        self.editor.refresh_from_db()
        from django.contrib.auth.models import User
        self.assertEqual(set(User.objects.get(pk=self.editor.pk).get_all_permissions()), before)

    def test_refreshing_an_old_token_does_not_add_content_scopes(self):
        _t, access, refresh = AccessToken.issue(client=self.public_client, user=self.restorer,
                                                scope="gallery:read gallery:write",
                                                audience=f"{BASE}/mcp")
        response = self.client.post("/mcp/token/", {
            "grant_type": "refresh_token", "refresh_token": refresh,
            "client_id": self.public_client.client_id, "resource": f"{BASE}/mcp",
            "scope": f"gallery:read {ALL_CONTENT}"})
        if response.status_code == 200:
            self.assertFalse(set(response.json()["scope"].split()) & set(oauth.CONTENT_SCOPES))
        else:
            self.assertEqual(response.status_code, 400)


class PermissionCommandTests(ContentTestCase):
    def run_command(self, *args):
        out = StringIO()
        call_command("content_permissions", *args, stdout=out)
        return out.getvalue()

    def test_dry_run_writes_nothing(self):
        before = Group.objects.count()
        output = self.run_command()
        self.assertIn("Dry run", output)
        self.assertEqual(Group.objects.count(), before)

    def test_apply_creates_the_three_groups_and_never_restore(self):
        users_before = {g.name: set(g.user_set.values_list("pk", flat=True))
                        for g in Group.objects.all()}
        self.run_command("--apply")
        for role in ROLES:
            group = Group.objects.get(name=role.name)
            codes = {(p.content_type.app_label, p.codename) for p in group.permissions.all()}
            self.assertEqual(codes, set(role.model_permissions))
            for never in NEVER_GRANTED:
                self.assertNotIn(never, codes)
            self.assertEqual(group.user_set.count(), 0)
        for name, members in users_before.items():
            self.assertEqual(set(Group.objects.get(name=name).user_set.values_list(
                "pk", flat=True)), members)
        self.assertIn("Nothing to change", self.run_command())

    def test_apply_narrows_a_hand_widened_group_and_leaves_others_alone(self):
        self.run_command("--apply")
        from sitecontent.tests.base import perm
        editors = Group.objects.get(name="Content editors")
        editors.permissions.add(perm("sitecontent.publish_content"))
        other = Group.objects.get(name="Test page publishers")
        other_perms = set(other.permissions.all())
        output = self.run_command()
        self.assertIn("publish_content", output)
        self.run_command("--apply")
        self.assertFalse(editors.permissions.filter(codename="publish_content").exists())
        self.assertEqual(set(other.permissions.all()), other_perms)

    def test_editor_role_cannot_publish(self):
        editor_role = [r for r in ROLES if r.name == "Content editors"][0]
        self.assertNotIn(("sitecontent", "publish_content"), editor_role.model_permissions)
        self.assertNotIn(("sitecontent", "restore_content"), editor_role.model_permissions)


class AdminViewTests(ContentTestCase):
    def test_admin_views_are_read_only(self):
        from django.contrib.auth.models import User
        from sitecontent.models import ContentOperation
        admin = User.objects.create_superuser("admin-test", password="x")
        self.client.force_login(admin)
        for name in ("content_operations", "content_changes", "content_batches",
                     "technical_sources"):
            listing = self.client.get(reverse(f"{name}:index"))
            self.assertEqual(listing.status_code, 200, name)
            with self.assertRaises(Exception):
                # No add view is registered, or it refuses.
                response = self.client.get(reverse(f"{name}:add"))
                if response.status_code in (302, 403, 404):
                    raise PermissionError
        self.assertEqual(ContentOperation.objects.count(), 0)

    def test_ordinary_users_cannot_see_the_records(self):
        self.client.force_login(self.editor)
        response = self.client.get(reverse("content_operations:index"))
        self.assertIn(response.status_code, (302, 403))

    def test_registered_tools_include_content(self):
        self.assertTrue(CONTENT_NAMES <= set(tools.BY_NAME))
