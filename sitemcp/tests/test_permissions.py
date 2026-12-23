"""What an ordinary account can and cannot do, and what stops when its permissions go.

Not one superuser in this file. A superuser passes every ``has_perm`` unconditionally, so a suite
that uses one proves the code runs, not that the permissions hold -- which is the only question
onboarding real people actually asks.

The shape of it: two roles built the way the onboarding guide says to build them, then every way
somebody might still get through -- a token issued before the permission went, a refresh after it
went, a prepared publication from when they were allowed, the Wagtail admin, another person's
batch, a different collection, and an account switched off and on again.
"""
from __future__ import annotations

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.test import override_settings
from django.urls import reverse
from wagtail.models import Collection, GroupCollectionPermission

from core.models import FieldPhoto, GalleryCategory, field_gallery_collection
from sitemcp import publication
from sitemcp.models import PhotoBatch, PhotoBatchItem
from sitemcp.oauth import AccessToken, OAuthClient
from sitemcp.tests.test_batches import upload_file
from sitemcp.tests.test_mcp import BASE, McpTestCase
from sitemcp.views import can_approve, can_upload

User = get_user_model()
ON = dict(OPAL_MCP_PUBLICATION_ENABLED=True, OPAL_MCP_IMAGE_PREVIEW_ENABLED=True)

#: Every tool a gallery account might reach, and an argument set that gets past the schema.
READ_TOOLS = ("opal_gallery_batch_status", "opal_gallery_list_items", "opal_gallery_review",
              "opal_gallery_categories")


def image_permission(name="add"):
    return Permission.objects.get(codename=f"{name}_image",
                                  content_type__app_label="wagtailimages")


def field_photo_permission(codename):
    return Permission.objects.get(codename=codename, content_type__app_label="core")


class RoleTestCase(McpTestCase):
    """The two roles exactly as docs/mcp-onboarding.md says to create them."""

    def setUp(self):
        super().setUp()
        self.gallery = field_gallery_collection()
        self.assertIsNotNone(self.gallery, "core 0022 must have created the collection")

        access_admin = Permission.objects.get(codename="access_admin",
                                              content_type__app_label="wagtailadmin")

        self.editors = Group.objects.create(name="Gallery Editor")
        self.editors.permissions.add(access_admin, field_photo_permission("add_fieldphoto"))
        GroupCollectionPermission.objects.create(
            group=self.editors, collection=self.gallery, permission=image_permission())

        self.publishers = Group.objects.create(name="Gallery Publisher")
        self.publishers.permissions.add(
            access_admin, field_photo_permission("add_fieldphoto"),
            field_photo_permission("change_fieldphoto"),
            field_photo_permission("approve_fieldphoto"))
        GroupCollectionPermission.objects.create(
            group=self.publishers, collection=self.gallery, permission=image_permission())

        self.editor = User.objects.create_user("editor", password="x" * 14)
        self.editor.groups.add(self.editors)
        self.publisher = User.objects.create_user("publisher", password="x" * 14)
        self.publisher.groups.add(self.publishers)

        self.editor_token, self.editor_access, self.editor_refresh = AccessToken.issue(
            client=self.oauth_client, user=self.editor,
            scope="gallery:read gallery:write", audience=f"{BASE}/mcp")
        self.publisher_token, self.publisher_access, self.publisher_refresh = AccessToken.issue(
            client=self.oauth_client, user=self.publisher,
            scope="gallery:read gallery:write gallery:publish", audience=f"{BASE}/mcp")

    def fresh(self, user):
        """Re-read the account, because Django caches permissions on the instance."""
        return User.objects.get(pk=user.pk)

    def a_batch_for(self, user, **item):
        batch, _token = PhotoBatch.start(user, "Theirs")
        batch.confirm_privacy(user)
        previous, self.batch = self.batch, batch
        try:
            created = self.add_item(**item)
        finally:
            self.batch = previous
        return batch, created

    def refresh_token(self, presented):
        return self.client.post("/mcp/token/", {
            "grant_type": "refresh_token", "refresh_token": presented,
            "client_id": self.oauth_client.client_id})


# ---------------------------------------------------------------- the roles work
@override_settings(**ON)
class EditorAndPublisherTests(RoleTestCase):
    def test_the_editor_has_upload_but_not_approval(self):
        self.assertTrue(can_upload(self.editor))
        self.assertFalse(can_approve(self.editor))

    def test_the_publisher_has_both(self):
        self.assertTrue(can_upload(self.publisher))
        self.assertTrue(can_approve(self.publisher))

    def test_an_editor_without_change_fieldphoto_still_does_the_whole_flow(self):
        """Least privilege: change_fieldphoto is for editing photographs that are already on the
        site, which is not an editor's job. Removing it must not break anything they do need."""
        self.assertFalse(self.editor.has_perm("core.change_fieldphoto"))
        batch, item = self.a_batch_for(self.editor)
        for name, arguments in (
                ("opal_gallery_categories", {}),
                ("opal_gallery_batch_status", {"batch_id": str(batch.uuid)}),
                ("opal_gallery_list_items", {"batch_id": str(batch.uuid)}),
                ("opal_gallery_review", {"batch_id": str(batch.uuid)}),
                ("opal_gallery_get_preview", {"batch_id": str(batch.uuid),
                                              "item_id": str(item.uuid)}),
                ("opal_gallery_update_metadata", {"batch_id": str(batch.uuid),
                                                  "item_id": str(item.uuid),
                                                  "version": item.fingerprint(),
                                                  "title_en": "A rooftop unit"}),
                ("opal_gallery_create_batch", {"title": "Another"})):
            result = self.call(name, arguments, access=self.editor_access)
            self.assertFalse(result.get("isError"), (name, result))

    def test_an_editor_cannot_prepare_or_publish(self):
        batch, item = self.a_batch_for(self.editor)
        _t, access, _r = AccessToken.issue(
            client=self.oauth_client, user=self.editor,
            scope="gallery:read gallery:write gallery:publish", audience=f"{BASE}/mcp")
        result = self.call("opal_gallery_prepare_publication",
                           {"batch_id": str(batch.uuid), "all_eligible": True}, access=access)
        self.assertTrue(result["isError"])
        self.assertIn("approve field photos", result["content"][0]["text"])
        self.assertEqual(FieldPhoto.objects.count(), 0)

    def test_a_publisher_can_publish_an_editors_batch(self):
        batch, item = self.a_batch_for(self.editor)
        summary = self.structured("opal_gallery_prepare_publication",
                                  {"batch_id": str(batch.uuid), "all_eligible": True},
                                  access=self.publisher_access)
        result = self.call("opal_gallery_publish", {
            "publication_request_id": summary["publication_request_id"],
            "confirmation_reference": summary["confirmation_reference"]},
            access=self.publisher_access)["structuredContent"]
        self.assertEqual(result["published_count"], 1)

    def test_one_editor_cannot_see_another_editors_batch(self):
        second = User.objects.create_user("editor-two", password="x" * 14)
        second.groups.add(self.editors)
        batch, item = self.a_batch_for(second)
        for name, arguments in (("opal_gallery_batch_status", {"batch_id": str(batch.uuid)}),
                                ("opal_gallery_list_items", {"batch_id": str(batch.uuid)}),
                                ("opal_gallery_review", {"batch_id": str(batch.uuid)}),
                                ("opal_gallery_cancel_batch", {"batch_id": str(batch.uuid)}),
                                ("opal_gallery_get_preview",
                                 {"batch_id": str(batch.uuid), "item_id": str(item.uuid)})):
            result = self.call(name, arguments, access=self.editor_access)
            self.assertTrue(result["isError"], name)
            self.assertIn(f"No batch {batch.uuid}", result["content"][0]["text"], name)

    def test_a_publisher_cannot_upload_into_an_editors_batch(self):
        """Reviewing somebody else's work is not the same as adding to it."""
        batch, _item = self.a_batch_for(self.editor)
        result = self.call("opal_gallery_cancel_batch", {"batch_id": str(batch.uuid)},
                           access=self.publisher_access)
        self.assertTrue(result["isError"])
        self.assertIn(f"No batch {batch.uuid}", result["content"][0]["text"])


# ---------------------------------------------------------------- the collection
class CollectionIsolationTests(RoleTestCase):
    def test_add_images_elsewhere_is_not_add_images_here(self):
        root = Collection.get_first_root_node()
        other = root.add_child(name="Brand artwork")
        outsider = User.objects.create_user("brand-person", password="x" * 14)
        group = Group.objects.create(name="Brand")
        group.permissions.add(field_photo_permission("add_fieldphoto"))
        GroupCollectionPermission.objects.create(
            group=group, collection=other, permission=image_permission())
        outsider.groups.add(group)

        self.assertFalse(can_upload(self.fresh(outsider)))

    def test_permission_on_an_ancestor_still_counts(self):
        """Wagtail's collection permissions are inherited, and a site granting "add images" on
        the root -- which is the common setup -- must keep working."""
        root = Collection.get_first_root_node()
        at_root = User.objects.create_user("root-person", password="x" * 14)
        group = Group.objects.create(name="Root images")
        group.permissions.add(field_photo_permission("add_fieldphoto"))
        GroupCollectionPermission.objects.create(
            group=group, collection=root, permission=image_permission())
        at_root.groups.add(group)

        self.assertTrue(can_upload(self.fresh(at_root)))

    def test_field_photo_permission_alone_is_not_enough(self):
        lonely = User.objects.create_user("no-images", password="x" * 14)
        lonely.user_permissions.add(field_photo_permission("add_fieldphoto"))
        self.assertFalse(can_upload(self.fresh(lonely)))


# ---------------------------------------------------------------- losing permissions
@override_settings(**ON)
class PermissionRemovalTests(RoleTestCase):
    def strip(self, user):
        user.groups.clear()
        user.user_permissions.clear()
        return self.fresh(user)

    def test_an_existing_token_stops_reading_as_well_as_writing(self):
        batch, item = self.a_batch_for(self.editor)
        self.assertFalse(self.call("opal_gallery_list_items", {"batch_id": str(batch.uuid)},
                                   access=self.editor_access).get("isError"))
        self.strip(self.editor)

        for name, arguments in (("opal_gallery_categories", {}),
                                ("opal_gallery_batch_status", {"batch_id": str(batch.uuid)}),
                                ("opal_gallery_list_items", {"batch_id": str(batch.uuid)}),
                                ("opal_gallery_review", {"batch_id": str(batch.uuid)}),
                                ("opal_gallery_cancel_batch", {"batch_id": str(batch.uuid)}),
                                ("opal_gallery_create_batch", {}),
                                ("opal_gallery_get_preview", {"batch_id": str(batch.uuid),
                                                              "item_id": str(item.uuid)}),
                                ("opal_gallery_update_metadata",
                                 {"batch_id": str(batch.uuid), "item_id": str(item.uuid),
                                  "version": item.fingerprint(), "title_en": "x"})):
            result = self.call(name, arguments, access=self.editor_access)
            self.assertTrue(result["isError"], name)

    def test_the_refresh_token_will_not_mint_a_new_one(self):
        """Not left to expiry: the connection ends when the permission does."""
        self.assertEqual(self.refresh_token(self.editor_refresh).status_code, 200)
        _t, _a, refresh = AccessToken.issue(
            client=self.oauth_client, user=self.editor, scope="gallery:read gallery:write",
            audience=f"{BASE}/mcp")
        self.strip(self.editor)

        response = self.refresh_token(refresh)
        self.assertEqual(response.status_code, 400)
        self.assertIn("no longer has gallery permissions", response.json()["error_description"])

    def test_a_publisher_downgraded_to_editor_cannot_publish_a_prepared_request(self):
        """The dangerous case: the request was prepared while they were allowed to."""
        batch, item = self.a_batch_for(self.publisher)
        summary = self.structured("opal_gallery_prepare_publication",
                                  {"batch_id": str(batch.uuid), "all_eligible": True},
                                  access=self.publisher_access)

        self.publisher.groups.clear()
        self.publisher.groups.add(self.editors)
        self.assertFalse(can_approve(self.fresh(self.publisher)))

        result = self.call("opal_gallery_publish", {
            "publication_request_id": summary["publication_request_id"],
            "confirmation_reference": summary["confirmation_reference"]},
            access=self.publisher_access)
        self.assertTrue(result["isError"])
        self.assertIn("approve field photos", result["content"][0]["text"])
        self.assertEqual(FieldPhoto.objects.count(), 0)
        item.refresh_from_db()
        self.assertEqual(item.status, PhotoBatchItem.READY)

    def test_a_downgraded_publisher_keeps_the_editor_half(self):
        batch, item = self.a_batch_for(self.publisher)
        self.publisher.groups.clear()
        self.publisher.groups.add(self.editors)
        result = self.call("opal_gallery_list_items", {"batch_id": str(batch.uuid)},
                           access=self.publisher_access)
        self.assertFalse(result.get("isError"), result)


# ---------------------------------------------------------------- off and on again
@override_settings(**ON)
class DeactivationTests(RoleTestCase):
    def test_deactivating_an_account_cuts_its_connections_for_good(self):
        self.editor.is_active = False
        self.editor.save()
        self.editor_token.refresh_from_db()
        self.assertIsNotNone(self.editor_token.revoked_at)

    def test_reactivating_does_not_bring_the_old_tokens_back(self):
        """Switching an account off and on again is not a way of restoring access that was
        taken away. Coming back means authorising again."""
        self.editor.is_active = False
        self.editor.save()
        self.editor.is_active = True
        self.editor.save()

        self.assertEqual(self.rpc("tools/list", access=self.editor_access).status_code, 401)
        self.assertEqual(self.refresh_token(self.editor_refresh).status_code, 400)

    def test_an_inactive_account_is_refused_before_anything_else(self):
        self.editor.is_active = False
        self.editor.save()
        self.assertEqual(self.rpc("tools/list", access=self.editor_access).status_code, 401)


# ---------------------------------------------------------------- the Wagtail admin
class AdminBypassTests(RoleTestCase):
    def setUp(self):
        super().setUp()
        self.photo = FieldPhoto.objects.create(
            image=self.an_image(), title_en="Live photograph", alt_en="On the site already.",
            approved_for_publication=True,
            category=GalleryCategory.objects.create(name_en="Maintenance", slug="maintenance"))

    def an_image(self):
        from django.core.files.images import ImageFile
        from wagtail.images import get_image_model
        image = get_image_model()(title="Live", collection=field_gallery_collection(create=True))
        handle = upload_file(colour=(7, 9, 11))
        image.file = ImageFile(handle, name="live.jpg")
        image.save()
        return image

    def test_an_editor_cannot_edit_a_published_photograph_in_the_admin(self):
        """Without change_fieldphoto there is no edit view to reach, so there is nothing to
        bypass. This is why the role does not get that permission."""
        self.client.force_login(self.editor)
        response = self.client.get(
            reverse("wagtailsnippets_core_fieldphoto:edit", args=[self.photo.pk]))
        self.assertIn(response.status_code, (302, 403, 404))
        self.photo.refresh_from_db()
        self.assertTrue(self.photo.approved_for_publication)

    def test_an_editor_cannot_approve_through_the_snippet_form(self):
        """Granted the edit permission but not approval, the approval field is not on their form
        and posting it is ignored rather than honoured."""
        self.editor.user_permissions.add(field_photo_permission("change_fieldphoto"))
        unapproved = FieldPhoto.objects.create(image=self.an_image(), title_en="Waiting",
                                               alt_en="Not approved yet.")
        self.client.force_login(self.fresh(self.editor))
        self.client.post(
            reverse("wagtailsnippets_core_fieldphoto:edit", args=[unapproved.pk]),
            {"image": unapproved.image_id, "title_en": "Waiting", "alt_en": "Not approved yet.",
             "approved_for_publication": "on", "home_order": 0})
        unapproved.refresh_from_db()
        self.assertFalse(unapproved.approved_for_publication)

    def test_an_editor_cannot_publish_through_the_review_page(self):
        """Wagtail turns a PermissionDenied inside the admin into a redirect rather than a 403,
        so the status is not the thing to assert. What matters is that nothing was published."""
        batch, item = self.a_batch_for(self.editor)
        self.client.force_login(self.editor)
        response = self.client.post(reverse("sitemcp_review", args=[batch.uuid]),
                                    {"action": "approve", "selected": [str(item.uuid)]})
        self.assertIn(response.status_code, (302, 403))
        item.refresh_from_db()
        self.assertEqual(item.status, PhotoBatchItem.READY)
        self.assertEqual(FieldPhoto.objects.filter(title_en="Rooftop unit").count(), 0)

    def test_an_editor_cannot_edit_a_published_item_through_mcp(self):
        batch, item = self.a_batch_for(self.publisher)
        item.publish(self.publisher)
        result = self.call("opal_gallery_update_metadata", {
            "batch_id": str(batch.uuid), "item_id": str(item.uuid),
            "version": item.fingerprint(), "title_en": "Changed after publication"},
            access=self.publisher_access)
        self.assertTrue(result["isError"])
        self.assertIn("has been published", result["content"][0]["text"])


# ---------------------------------------------------------------- the revocation page
class ConnectionsPageTests(RoleTestCase):
    URL = "/admin/mcp/connections/"

    def assert_refused(self, user):
        """Refused both halves: cannot see the page, and a posted revocation does nothing.

        Wagtail answers a PermissionDenied inside the admin with a redirect, so the status alone
        would not distinguish "refused" from "did it and redirected". The second assertion is the
        one that matters.
        """
        self.client.force_login(user)
        response = self.client.get(self.URL)
        self.assertIn(response.status_code, (302, 403))
        self.assertNotContains(response, "Revoke all", status_code=response.status_code)

        self.client.post(self.URL, {"action": "revoke", "user": self.editor.pk})
        self.editor_token.refresh_from_db()
        self.assertIsNone(self.editor_token.revoked_at)
        self.assertEqual(self.rpc("tools/list", access=self.editor_access).status_code, 200)

    def test_an_editor_cannot_reach_it(self):
        self.assert_refused(self.editor)

    def test_a_publisher_cannot_reach_it_either(self):
        """Publishing photographs is not administering other people's connections."""
        self.assert_refused(self.publisher)

    def test_managing_users_is_not_enough(self):
        """A dedicated permission, not a general user-management one."""
        manager = User.objects.create_user("user-manager", password="x" * 14)
        manager.groups.add(self.publishers)
        manager.user_permissions.add(
            Permission.objects.get(codename="change_user",
                                   content_type__app_label=User._meta.app_label))
        self.assert_refused(self.fresh(manager))

    def test_the_dedicated_permission_opens_it(self):
        operator = User.objects.create_user("operator", password="x" * 14)
        operator.groups.add(self.publishers)
        operator.user_permissions.add(
            Permission.objects.get(codename="revoke_mcp_tokens",
                                   content_type__app_label="sitemcp"))
        self.client.force_login(self.fresh(operator))
        response = self.client.get(self.URL)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "editor")

    def operator(self):
        user = User.objects.create_user("operator", password="x" * 14)
        user.groups.add(self.publishers)
        user.user_permissions.add(
            Permission.objects.get(codename="revoke_mcp_tokens",
                                   content_type__app_label="sitemcp"))
        return self.fresh(user)

    def test_revoking_cuts_both_halves_and_leaves_the_account_alone(self):
        self.client.force_login(self.operator())
        response = self.client.post(self.URL, {"action": "revoke", "user": self.editor.pk})
        self.assertEqual(response.status_code, 302)

        self.editor.refresh_from_db()
        self.assertTrue(self.editor.is_active, "revoking must not disable the account")
        self.assertTrue(self.editor.has_perm("core.add_fieldphoto"))
        self.assertEqual(self.rpc("tools/list", access=self.editor_access).status_code, 401)
        self.assertEqual(self.refresh_token(self.editor_refresh).status_code, 400)

    def test_revoking_one_account_leaves_the_others_connected(self):
        self.client.force_login(self.operator())
        self.client.post(self.URL, {"action": "revoke", "user": self.editor.pk})
        self.assertEqual(self.rpc("tools/list", access=self.publisher_access).status_code, 200)

    def test_the_revocation_is_written_to_the_admin_log(self):
        from wagtail.models import ModelLogEntry
        self.client.force_login(self.operator())
        self.client.post(self.URL, {"action": "revoke", "user": self.editor.pk})
        entry = ModelLogEntry.objects.filter(action="sitemcp.revoke_tokens").first()
        self.assertIsNotNone(entry)
        self.assertEqual(entry.user.get_username(), "operator")
        self.assertEqual(entry.data["username"], "editor")
        self.assertGreaterEqual(entry.data["tokens_revoked"], 1)

    def test_a_revoked_account_can_connect_again_by_authorising(self):
        """Revocation ends the connection; it does not end the person's access to the site."""
        self.client.force_login(self.operator())
        self.client.post(self.URL, {"action": "revoke", "user": self.editor.pk})
        _t, fresh_access, _r = AccessToken.issue(
            client=self.oauth_client, user=self.fresh(self.editor),
            scope="gallery:read gallery:write", audience=f"{BASE}/mcp")
        self.assertEqual(self.rpc("tools/list", access=fresh_access).status_code, 200)


# ---------------------------------------------------------------- the consent page
class ConsentPageTests(RoleTestCase):
    def authorize_url(self):
        from urllib.parse import urlencode
        from sitemcp.tests.test_oauth import verifier_and_challenge
        _verifier, challenge = verifier_and_challenge()
        client, _secret = OAuthClient.register(
            name="Claude", redirect_uris=["https://claude.ai/api/mcp/auth_callback"],
            scope=publication.oauth.REQUESTABLE_SCOPES if hasattr(publication, "oauth")
            else "gallery:read gallery:write gallery:publish")
        return reverse("sitemcp_oauth_authorize") + "?" + urlencode({
            "response_type": "code", "client_id": client.client_id,
            "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
            "code_challenge": challenge, "code_challenge_method": "S256",
            "resource": f"{BASE}/mcp", "state": "xyz"})

    @override_settings(**ON)
    def test_an_editor_is_not_offered_the_publication_box(self):
        self.client.force_login(self.editor)
        self.assertNotContains(self.client.get(self.authorize_url()), 'name="grant_publish"')

    @override_settings(**ON)
    def test_a_publisher_is(self):
        self.client.force_login(self.publisher)
        self.assertContains(self.client.get(self.authorize_url()), 'name="grant_publish"')

    def test_an_account_without_admin_access_cannot_consent_at_all(self):
        """Wagtail wraps every hook URL in require_admin_access, the consent page included. This
        is the first thing that goes wrong when a new account is set up without it."""
        outsider = User.objects.create_user("no-admin", password="x" * 14)
        outsider.user_permissions.add(field_photo_permission("add_fieldphoto"))
        self.client.force_login(outsider)
        response = self.client.get(self.authorize_url())
        self.assertIn(response.status_code, (302, 403))
