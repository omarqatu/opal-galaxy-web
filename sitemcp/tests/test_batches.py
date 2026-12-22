"""The upload batch pipeline: storage, privacy confirmation, isolation and publication."""
from __future__ import annotations

import io
import re

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from wagtail.images import get_image_model

from core.models import FieldPhoto, GalleryCategory
from sitemcp import privacy, storage
from sitemcp.models import MAX_ITEMS_PER_BATCH, PhotoBatch, PhotoBatchItem, PublicationRecord

User = get_user_model()


def photo_bytes(size=(800, 600), colour=(90, 110, 130), fmt="JPEG", exif=None) -> bytes:
    """A small synthetic photograph.

    The block drawn from `colour` has to be big and contrasty: JPEG quantisation flattens a few
    tweaked pixels back into the same bytes, and two images meant to differ then hash alike.
    """
    from PIL import ImageDraw
    image = Image.new("RGB", size, (90, 110, 130))
    draw = ImageDraw.Draw(image)
    left = 20 + (colour[0] % 24) * 12
    top = 20 + (colour[1] % 24) * 8
    draw.rectangle([left, top, left + 180, top + 140], fill=colour)
    draw.ellipse([left + 20, top + 20, left + 90, top + 90],
                 fill=(255 - colour[0], 255 - colour[1], 255 - colour[2]))
    buffer = io.BytesIO()
    if exif is not None:
        image.save(buffer, format=fmt, exif=exif)
    else:
        image.save(buffer, format=fmt)
    return buffer.getvalue()


def upload_file(name="photo.jpg", **kwargs) -> SimpleUploadedFile:
    return SimpleUploadedFile(name, photo_bytes(**kwargs), content_type="image/jpeg")


class StorageTests(TestCase):
    """Preparation on the way in: validation, orientation, metadata removal."""

    def test_a_file_that_is_not_an_image_is_refused(self):
        bad = SimpleUploadedFile("notes.jpg", b"this is not a photograph", content_type="image/jpeg")
        with self.assertRaises(ValidationError):
            storage.prepare(bad, "00000000-0000-0000-0000-000000000001")

    def test_an_unsupported_format_is_refused(self):
        buffer = io.BytesIO()
        Image.new("RGB", (40, 40)).save(buffer, format="BMP")
        bad = SimpleUploadedFile("photo.bmp", buffer.getvalue(), content_type="image/bmp")
        with self.assertRaises(ValidationError) as refusal:
            storage.prepare(bad, "00000000-0000-0000-0000-000000000002")
        self.assertIn("not an accepted photograph format", str(refusal.exception))

    def test_an_empty_file_is_refused(self):
        with self.assertRaises(ValidationError):
            storage.prepare(SimpleUploadedFile("x.jpg", b"", content_type="image/jpeg"),
                            "00000000-0000-0000-0000-000000000003")

    def test_metadata_is_dropped_by_rebuilding_the_image(self):
        source = Image.new("RGB", (120, 90), (10, 20, 30))
        buffer = io.BytesIO()
        source.save(buffer, format="JPEG", comment=b"private note")
        original = buffer.getvalue()
        self.assertIn(b"private note", original)

        prepared = storage.prepare(
            SimpleUploadedFile("p.jpg", original, content_type="image/jpeg"),
            "00000000-0000-0000-0000-000000000004")
        stored = storage.item_path("00000000-0000-0000-0000-000000000004",
                                   prepared["stored_name"]).read_bytes()
        self.assertNotIn(b"private note", stored)

        with Image.open(io.BytesIO(stored)) as reopened:
            self.assertFalse(reopened.info.get("exif"))
            self.assertFalse(reopened.info.get("comment"))

    def test_exif_orientation_is_applied_to_the_pixels(self):
        """Orientation 6 means "rotate for display". The reviewer sees the corrected pixels, so
        the stored file has to be corrected too, or the published photograph is on its side."""
        tall = Image.new("RGB", (100, 300), (200, 200, 200))
        buffer = io.BytesIO()
        exif = Image.Exif()
        exif[0x0112] = 6
        tall.save(buffer, format="JPEG", exif=exif)

        prepared = storage.prepare(
            SimpleUploadedFile("rotated.jpg", buffer.getvalue(), content_type="image/jpeg"),
            "00000000-0000-0000-0000-000000000005")
        # 100x300 with orientation 6 displays as 300x100.
        self.assertEqual((prepared["width"], prepared["height"]), (300, 100))

    def test_a_stored_name_cannot_escape_its_batch(self):
        with self.assertRaises(ValidationError):
            storage.item_path("00000000-0000-0000-0000-000000000006", "../../secrets.txt")

    def test_identical_photographs_hash_identically(self):
        data = photo_bytes()
        batch = "00000000-0000-0000-0000-000000000007"
        first = storage.prepare(SimpleUploadedFile("a.jpg", data), batch)
        second = storage.prepare(SimpleUploadedFile("b.jpg", data), batch)
        self.assertEqual(first["sha256"], second["sha256"])
        self.assertNotEqual(first["stored_name"], second["stored_name"])


class BatchTestCase(TestCase):
    """Shared set-up: an uploader, an approver, and a batch ready to receive photographs."""

    def setUp(self):
        from django.contrib.auth.models import Permission
        from wagtail.models import Collection, GroupCollectionPermission
        from django.contrib.auth.models import Group

        self.uploader = User.objects.create_user("uploader", password="x" * 14)
        self.approver = User.objects.create_user("approver", password="x" * 14)
        self.stranger = User.objects.create_user("stranger", password="x" * 14)

        group = Group.objects.create(name="gallery")
        for codename, app in (("add_fieldphoto", "core"), ("change_fieldphoto", "core")):
            group.permissions.add(Permission.objects.get(codename=codename,
                                                         content_type__app_label=app))
        root = Collection.get_first_root_node()
        GroupCollectionPermission.objects.create(
            group=group, collection=root,
            permission=Permission.objects.get(codename="add_image",
                                              content_type__app_label="wagtailimages"))
        for user in (self.uploader, self.approver):
            user.groups.add(group)
            user.user_permissions.add(Permission.objects.get(
                codename="access_admin", content_type__app_label="wagtailadmin"))
        self.approver.user_permissions.add(Permission.objects.get(
            codename="approve_fieldphoto", content_type__app_label="core"))

        self.category = GalleryCategory.objects.create(name_en="Installations", slug="installations")
        self.batch, self.token = PhotoBatch.start(self.uploader, "December rooftops")

    def sign_in(self, user):
        self.client.force_login(user)
        session = self.client.session
        session[f"batch-token:{self.batch.uuid}"] = self.token
        session.save()

    def publish_through_page(self, *, selected=None, everything=False, extra=None):
        """Drive the real two-step flow: choose, then confirm what the screen listed."""
        data = {"action": "approve_all" if everything else "approve"}
        if selected:
            data["selected"] = [str(u) for u in selected]
        data.update(extra or {})
        first = self.client.post(reverse("sitemcp_review", args=[self.batch.uuid]), data)
        if first.status_code != 200:
            return first                      # refused before the confirmation screen
        confirmed = [value for _n, value in
                     re.findall(r'name="(confirmed)" value="([^"]+)"', first.content.decode())]
        if not confirmed:
            return first
        return self.client.post(reverse("sitemcp_review", args=[self.batch.uuid]),
                                {"action": "approve_confirm", "confirmed": confirmed})

    def add_item(self, *, status=PhotoBatchItem.READY, colour=(10, 20, 30), **extra):
        """An item with complete, publishable metadata. Any field can be overridden."""
        prepared = storage.prepare(upload_file(colour=colour), self.batch.uuid)
        fields = {
            "batch": self.batch, "original_name": "photo.jpg", "status": status,
            "title_en": "Rooftop unit", "title_ar": "وحدة على السطح",
            "alt_en": "A rooftop condensing unit.", "alt_ar": "وحدة تكثيف على السطح.",
            "caption_en": "Installed on a rooftop.", "caption_ar": "مركّبة على السطح.",
            "category": self.category, "metadata_source": "manual",
        }
        fields.update(prepared)
        fields.update(extra)
        return PhotoBatchItem.objects.create(**fields)


class PrivacyConfirmationTests(BatchTestCase):
    def test_the_upload_page_asks_before_it_accepts_anything(self):
        self.sign_in(self.uploader)
        page = self.client.get(reverse("sitemcp_upload", args=[self.batch.uuid]))
        self.assertEqual(page.status_code, 200)
        body = page.content.decode()
        self.assertIn("Please ensure that all photographs are ready for publication", body)
        self.assertIn("يرجى التأكد من أن جميع الصور جاهزة للنشر", body)
        self.assertIn("I confirm that these photographs are suitable for publication", body)
        self.assertIn("أؤكد أن هذه الصور مناسبة للنشر", body)

    def test_an_upload_without_the_confirmation_is_refused_by_the_server(self):
        """The page is a courtesy. This is the control."""
        self.sign_in(self.uploader)
        self.assertIsNone(self.batch.privacy_confirmed_at)
        response = self.client.post(reverse("sitemcp_upload_file", args=[self.batch.uuid]),
                                    {"file": upload_file()})
        self.assertEqual(response.status_code, 409)
        self.assertIn("privacy confirmation", response.json()["error"])
        self.assertEqual(self.batch.items.count(), 0)

    def test_confirming_records_who_when_and_which_version(self):
        self.sign_in(self.uploader)
        self.client.post(reverse("sitemcp_upload", args=[self.batch.uuid]),
                         {"action": "confirm-privacy", "confirm": "yes"})
        self.batch.refresh_from_db()
        self.assertIsNotNone(self.batch.privacy_confirmed_at)
        self.assertEqual(self.batch.privacy_confirmed_by, self.uploader)
        self.assertEqual(self.batch.privacy_notice_version, privacy.CURRENT_VERSION)

    def test_an_unticked_box_confirms_nothing(self):
        self.sign_in(self.uploader)
        self.client.post(reverse("sitemcp_upload", args=[self.batch.uuid]),
                         {"action": "confirm-privacy"})
        self.batch.refresh_from_db()
        self.assertIsNone(self.batch.privacy_confirmed_at)

    def test_an_unknown_notice_version_cannot_be_recorded(self):
        with self.assertRaises(ValueError):
            self.batch.confirm_privacy(self.uploader, version="not-a-version")

    def test_the_notice_never_claims_photographs_were_inspected(self):
        text = privacy.as_dict()
        self.assertFalse(text["automated_privacy_inspection"])
        for value in (text["english"]["notice"], text["arabic"]["notice"]):
            for claim in ("automatically", "we checked", "scanned", "detected"):
                self.assertNotIn(claim, value.lower())


class UploadTests(BatchTestCase):
    def setUp(self):
        super().setUp()
        self.batch.confirm_privacy(self.uploader)

    def test_a_photograph_is_accepted_and_stored_privately(self):
        self.sign_in(self.uploader)
        response = self.client.post(reverse("sitemcp_upload_file", args=[self.batch.uuid]),
                                    {"file": upload_file()})
        self.assertEqual(response.status_code, 200, response.content)
        item = self.batch.items.get()
        self.assertTrue(item.path.exists())
        self.assertIn("/private/batches/", str(item.path))

    def test_pending_originals_are_outside_media_root(self):
        """The whole privacy design rests on this one fact, so it gets its own test."""
        from django.conf import settings
        self.sign_in(self.uploader)
        self.client.post(reverse("sitemcp_upload_file", args=[self.batch.uuid]),
                         {"file": upload_file()})
        item = self.batch.items.get()
        self.assertFalse(str(item.path).startswith(str(settings.MEDIA_ROOT)))

    def test_an_exact_duplicate_is_rejected(self):
        self.sign_in(self.uploader)
        data = photo_bytes()
        first = self.client.post(reverse("sitemcp_upload_file", args=[self.batch.uuid]),
                                 {"file": SimpleUploadedFile("a.jpg", data)})
        self.assertEqual(first.status_code, 200)
        second = self.client.post(reverse("sitemcp_upload_file", args=[self.batch.uuid]),
                                  {"file": SimpleUploadedFile("different-name.jpg", data)})
        self.assertEqual(second.status_code, 409)
        self.assertTrue(second.json()["duplicate"])
        self.assertEqual(self.batch.items.count(), 1)

    def test_a_rejected_duplicate_leaves_no_file_behind(self):
        self.sign_in(self.uploader)
        data = photo_bytes()
        self.client.post(reverse("sitemcp_upload_file", args=[self.batch.uuid]),
                         {"file": SimpleUploadedFile("a.jpg", data)})
        before = len(list(storage.batch_dir(self.batch.uuid).iterdir()))
        self.client.post(reverse("sitemcp_upload_file", args=[self.batch.uuid]),
                         {"file": SimpleUploadedFile("b.jpg", data)})
        self.assertEqual(len(list(storage.batch_dir(self.batch.uuid).iterdir())), before)

    def test_an_invalid_file_is_refused_with_a_readable_reason(self):
        self.sign_in(self.uploader)
        response = self.client.post(
            reverse("sitemcp_upload_file", args=[self.batch.uuid]),
            {"file": SimpleUploadedFile("x.jpg", b"nope", content_type="image/jpeg")})
        self.assertEqual(response.status_code, 400)
        self.assertIn("not a photograph", response.json()["error"])

    def test_the_batch_limit_is_enforced(self):
        for index in range(MAX_ITEMS_PER_BATCH):
            self.add_item(colour=(index, 40, 60))
        allowed, reason = self.batch.upload_allowed(self.uploader)
        self.assertFalse(allowed)
        self.assertIn(str(MAX_ITEMS_PER_BATCH), reason)

    def test_an_expired_link_stops_accepting(self):
        self.batch.upload_expires = timezone.now() - timezone.timedelta(minutes=1)
        self.batch.save(update_fields=["upload_expires"])
        self.sign_in(self.uploader)
        response = self.client.post(reverse("sitemcp_upload_file", args=[self.batch.uuid]),
                                    {"file": upload_file()})
        self.assertEqual(response.status_code, 409)
        self.assertIn("expired", response.json()["error"])

    def test_a_wrong_token_is_not_enough_even_for_the_owner(self):
        self.client.force_login(self.uploader)
        session = self.client.session
        session[f"batch-token:{self.batch.uuid}"] = "wrong-token"
        session.save()
        response = self.client.post(reverse("sitemcp_upload_file", args=[self.batch.uuid]),
                                    {"file": upload_file()})
        self.assertEqual(response.status_code, 404)

    def test_signing_in_is_required(self):
        response = self.client.post(reverse("sitemcp_upload_file", args=[self.batch.uuid]),
                                    {"file": upload_file()})
        self.assertIn(response.status_code, (302, 403))
        self.assertEqual(self.batch.items.count(), 0)


class IsolationTests(BatchTestCase):
    """One person's batch is invisible to another, token or no token.

    Wagtail turns PermissionDenied inside the admin into a redirect rather than a bare 403, so
    these assert what actually matters -- that no content comes back and no data changes -- and
    only then that the response is a refusal of some shape.
    """

    def setUp(self):
        super().setUp()
        self.batch.confirm_privacy(self.uploader)
        self.item = self.add_item()
        # Put the stranger inside the admin, so these exercise our own ownership checks rather
        # than Wagtail's front door. A user who is not in the admin at all is covered below.
        from django.contrib.auth.models import Permission
        self.stranger.user_permissions.add(Permission.objects.get(
            codename="access_admin", content_type__app_label="wagtailadmin"))

    def assertRefused(self, response):
        self.assertNotEqual(response.status_code, 200)
        if response.status_code == 302:
            self.assertNotIn("batch", response["Location"].rstrip("/").split("/")[-1])

    def test_another_user_cannot_open_the_upload_page(self):
        self.client.force_login(self.stranger)
        session = self.client.session
        session[f"batch-token:{self.batch.uuid}"] = self.token
        session.save()
        response = self.client.get(reverse("sitemcp_upload", args=[self.batch.uuid]))
        self.assertRefused(response)

    def test_another_user_cannot_upload_into_it_even_with_the_token(self):
        self.client.force_login(self.stranger)
        session = self.client.session
        session[f"batch-token:{self.batch.uuid}"] = self.token
        session.save()
        response = self.client.post(reverse("sitemcp_upload_file", args=[self.batch.uuid]),
                                    {"file": upload_file()})
        self.assertRefused(response)
        self.assertEqual(self.batch.items.count(), 1)

    def test_another_user_cannot_review_it(self):
        self.client.force_login(self.stranger)
        response = self.client.get(reverse("sitemcp_review", args=[self.batch.uuid]))
        self.assertRefused(response)
        self.assertNotIn(b"Rooftop unit", response.content)

    def test_another_user_cannot_read_a_pending_photograph(self):
        self.client.force_login(self.stranger)
        response = self.client.get(
            reverse("sitemcp_item_file", args=[self.batch.uuid, self.item.uuid]))
        self.assertRefused(response)

    def test_a_user_outside_the_admin_is_turned_away_at_the_door(self):
        outsider = User.objects.create_user("outsider", password="x" * 14)
        self.client.force_login(outsider)
        for name, args in (("sitemcp_review", [self.batch.uuid]),
                           ("sitemcp_upload", [self.batch.uuid]),
                           ("sitemcp_item_file", [self.batch.uuid, self.item.uuid])):
            response = self.client.get(reverse(name, args=args))
            self.assertEqual(response.status_code, 302)
            self.assertIn("/admin/login/", response["Location"])

    def test_a_pending_photograph_is_not_served_to_anonymous_visitors(self):
        response = self.client.get(
            reverse("sitemcp_item_file", args=[self.batch.uuid, self.item.uuid]))
        self.assertNotEqual(response.status_code, 200)

    def test_the_owner_can_read_it_and_it_is_never_cached(self):
        self.sign_in(self.uploader)
        response = self.client.get(
            reverse("sitemcp_item_file", args=[self.batch.uuid, self.item.uuid]))
        self.assertEqual(response.status_code, 200)
        # Wagtail's admin middleware adds its own directives; ours must still be among them.
        self.assertIn("no-store", response["Cache-Control"])
        self.assertIn("private", response["Cache-Control"])

    def test_an_approver_may_review_a_batch_they_did_not_upload(self):
        """The photographer and the approver are usually different people."""
        self.client.force_login(self.approver)
        response = self.client.get(reverse("sitemcp_review", args=[self.batch.uuid]))
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Rooftop unit", response.content)

    def test_an_approver_still_cannot_upload_into_someone_else_s_batch(self):
        """Reviewing another person's batch is allowed; writing into it is not."""
        self.client.force_login(self.approver)
        session = self.client.session
        session[f"batch-token:{self.batch.uuid}"] = self.token
        session.save()
        response = self.client.post(reverse("sitemcp_upload_file", args=[self.batch.uuid]),
                                    {"file": upload_file(colour=(7, 9, 11))})
        self.assertRefused(response)
        self.assertEqual(self.batch.items.count(), 1)


class PublicationTests(BatchTestCase):
    def setUp(self):
        super().setUp()
        self.batch.confirm_privacy(self.uploader)
        self.item = self.add_item()

    def test_approval_creates_the_image_and_the_field_photo(self):
        photo = self.item.publish(self.approver)
        self.assertIsInstance(photo, FieldPhoto)
        self.assertTrue(photo.approved_for_publication)
        self.assertEqual(photo.title_en, "Rooftop unit")
        self.assertEqual(photo.title_ar, "وحدة على السطح")
        self.assertEqual(photo.category, self.category)
        self.assertEqual(get_image_model().objects.count(), 1)

    def test_a_newly_published_photograph_is_not_featured_and_not_on_the_home_page(self):
        photo = self.item.publish(self.approver)
        self.assertFalse(photo.featured)
        self.assertFalse(photo.show_on_homepage)

    def test_publication_is_idempotent(self):
        """A repeated request must not produce a second photograph of the same file."""
        first = self.item.publish(self.approver)
        second = self.item.publish(self.approver)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(FieldPhoto.objects.count(), 1)
        self.assertEqual(get_image_model().objects.count(), 1)
        self.assertEqual(PublicationRecord.objects.count(), 1)

    def test_the_upload_signal_does_not_create_a_second_field_photo(self):
        """core.photo_for_uploaded_image fires when the Image lands in the gallery collection.
        We reuse that record rather than adding our own beside it."""
        self.item.publish(self.approver)
        image = get_image_model().objects.get()
        self.assertEqual(FieldPhoto.objects.filter(image=image).count(), 1)

    def test_nothing_is_published_without_a_privacy_confirmation(self):
        self.batch.privacy_confirmed_at = None
        self.batch.save(update_fields=["privacy_confirmed_at"])
        self.item.refresh_from_db()
        with self.assertRaises(ValueError):
            self.item.publish(self.approver)
        self.assertEqual(FieldPhoto.objects.count(), 0)

    def test_a_rejected_item_cannot_be_published(self):
        self.item.reject(self.approver)
        with self.assertRaises(ValueError):
            self.item.publish(self.approver)
        self.assertEqual(FieldPhoto.objects.count(), 0)

    def test_a_user_without_the_approve_permission_cannot_publish_through_the_page(self):
        self.client.force_login(self.uploader)
        response = self.publish_through_page(selected=[self.item.uuid])
        # Wagtail redirects a refused admin action instead of returning 403; what matters is that
        # nothing reached the gallery.
        self.assertNotEqual(response.status_code, 200)
        self.assertEqual(FieldPhoto.objects.count(), 0)
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, PhotoBatchItem.READY)

    def test_an_approver_can_publish_through_the_page(self):
        self.client.force_login(self.approver)
        response = self.publish_through_page(selected=[self.item.uuid])
        self.assertEqual(response.status_code, 302)
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, PhotoBatchItem.APPROVED)
        self.assertEqual(FieldPhoto.objects.filter(approved_for_publication=True).count(), 1)

    def test_edits_on_the_review_page_are_what_gets_published(self):
        """A suggestion has no authority. Whatever the person typed is what goes on the site."""
        self.client.force_login(self.approver)
        prefix = f"item-{self.item.uuid}-"
        self.publish_through_page(selected=[self.item.uuid], extra={
            f"{prefix}present": "1",
            f"{prefix}title_en": "Corrected title", f"{prefix}title_ar": "عنوان مصحّح",
            f"{prefix}alt_en": "A corrected description of the unit.",
            f"{prefix}alt_ar": "وصف مصحّح للوحدة المركّبة.",
            f"{prefix}caption_en": "Corrected caption", f"{prefix}caption_ar": "تعليق مصحّح",
            f"{prefix}category": str(self.category.pk)})
        photo = FieldPhoto.objects.get()
        self.assertEqual(photo.title_en, "Corrected title")
        self.assertEqual(photo.alt_ar, "وصف مصحّح للوحدة المركّبة.")

    def test_bulk_approval_publishes_every_ready_item(self):
        self.add_item(colour=(200, 10, 10))
        self.add_item(colour=(10, 200, 10))
        self.client.force_login(self.approver)
        self.publish_through_page(everything=True)
        self.assertEqual(FieldPhoto.objects.filter(approved_for_publication=True).count(), 3)

    def test_bulk_approval_leaves_rejected_items_alone(self):
        other = self.add_item(colour=(200, 10, 10))
        other.reject(self.approver)
        self.client.force_login(self.approver)
        self.publish_through_page(everything=True)
        self.assertEqual(FieldPhoto.objects.count(), 1)

    def test_the_home_page_limit_still_holds_after_publishing(self):
        from core.models import HomePage
        for index in range(3):
            self.add_item(colour=(index * 40, 10, 10)).publish(self.approver)
        FieldPhoto.objects.update(show_on_homepage=True)
        home = HomePage.objects.first()
        if home:
            self.assertLessEqual(len(home.home_gallery()), HomePage.HOME_GALLERY_LIMIT)


class PublicationRecordTests(BatchTestCase):
    def setUp(self):
        super().setUp()
        self.batch.confirm_privacy(self.uploader)
        self.item = self.add_item()

    def test_the_record_captures_the_confirmation_that_allowed_it(self):
        self.item.publish(self.approver)
        record = PublicationRecord.objects.get()
        self.assertEqual(record.approved_by_username, "approver")
        self.assertEqual(record.privacy_confirmed_by_username, "uploader")
        self.assertEqual(record.privacy_notice_version, privacy.CURRENT_VERSION)
        self.assertEqual(record.published_metadata["title_en"], "Rooftop unit")

    def test_the_record_survives_the_batch_being_deleted(self):
        """Batches are temporary by design. The audit trail is not."""
        self.item.publish(self.approver)
        batch_uuid = self.batch.uuid
        self.batch.delete()
        record = PublicationRecord.objects.get()
        self.assertEqual(record.batch_uuid, batch_uuid)
        self.assertEqual(record.approved_by_username, "approver")
        self.assertEqual(record.privacy_notice_version, privacy.CURRENT_VERSION)

    def test_the_record_survives_the_photograph_being_withdrawn(self):
        photo = self.item.publish(self.approver)
        photo.delete()
        record = PublicationRecord.objects.get()
        self.assertIsNone(record.photo)
        self.assertEqual(record.original_name, "photo.jpg")
