"""core 0017-0019 run for real, forwards and backwards, against a populated database.

These are the migrations that moved the contact details out of Company details, so what matters is
not that they run but that nothing is lost on the way there and nothing is lost on the way back.
The executor is driven directly rather than the functions being replayed, because the columns the
data comes from no longer exist on the live models.
"""
import datetime
import importlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings

LATEST = "0019_companysettings_contact_cleanup"
BEFORE = "0016_lead"

# Company details exactly as the live site holds it, the self-contradicting hours text included.
OLD = {
    "legal_name": "Opal Galaxy Air Condition Trading L.L.C",
    "short_name": "OPAL GALAXY",
    "phone": "+971541981593",
    "phone_display": "+971 54 198 1593",
    "whatsapp": "971541981593",
    "email": "info@opalgalaxy.ae",
    "address": "St152 – Port Saeed, Deira, Dubai – UAE",
    "hours_short_en": "Saturday – Thursday 8:00 – 18:00",
    "hours_short_ar": "السبت – الخميس 8:00 – 18:00",
    "hours_full_en": "Saturday – Thursday, 8:00 – 18:00 · Sunday closed",
    "hours_full_ar": "السبت – الخميس، 8:00 – 18:00 · الأحد عطلة",
}
NUMBERS = {"whatsapp_number": "971541981593", "call_number": "971541981593", "whatsapp_enabled": False}


class ContactSettingsMigrationTests(TransactionTestCase):
    def setUp(self):
        self.archive = TemporaryDirectory()
        self.addCleanup(self.archive.cleanup)
        # Registered first, so it runs last: every app back at its newest migration. Migrating
        # core backwards also unapplies other apps' migrations that depend on later core ones.
        self.addCleanup(self.migrate_everything_to_top)
        self.addCleanup(self.migrate, LATEST)        # whatever happens, leave the database at the top

    def migrate_everything_to_top(self):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(executor.loader.graph.leaf_nodes())

    def migrate(self, target):
        """Run the real migrations to `target` and return the model registry of that state."""
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate([("core", target)])
        executor.loader.build_graph()
        return executor.loader.project_state([("core", target)]).apps

    def start_before(self, numbers=True, **company):
        """Go back to 0016 and fill Company details and the numbers as the live site has them."""
        apps = self.migrate(BEFORE)
        Site = apps.get_model("wagtailcore", "Site")
        CompanySettings = apps.get_model("core", "CompanySettings")
        ContactNumbers = apps.get_model("core", "ContactNumbers")
        CompanySettings.objects.all().delete()
        CompanySettings.objects.create(**{**OLD, **company})
        site = Site.objects.first() or self.make_site(apps)
        if numbers:
            ContactNumbers.objects.update_or_create(site=site, defaults=dict(NUMBERS))
        return apps

    @staticmethod
    def make_site(apps):
        """A default site, for the runs where the flush between tests took Wagtail's own away."""
        Page = apps.get_model("wagtailcore", "Page")
        Site = apps.get_model("wagtailcore", "Site")
        ContentType = apps.get_model("contenttypes", "ContentType")
        Locale = apps.get_model("wagtailcore", "Locale")
        content_type, _ = ContentType.objects.get_or_create(app_label="wagtailcore", model="page")
        locale, _ = Locale.objects.get_or_create(language_code="en")
        root = Page.objects.filter(depth=1).first() or Page.objects.create(
            title="Root", slug="root", content_type=content_type, path="0001", depth=1, numchild=0,
            url_path="/", locale=locale)
        return Site.objects.create(hostname="localhost", port=80, root_page=root, is_default_site=True,
                                   site_name="Test")

    def forward(self):
        apps = self.migrate(LATEST)
        return apps.get_model("core", "ContactNumbers").objects.get()

    # ------------------------------------------------------------------ forwards
    @override_settings()
    def test_every_value_moves_across_and_nothing_entered_before_is_disturbed(self):
        with self.settings(DATA_DIR=Path(self.archive.name)):
            self.start_before()
            contact = self.forward()
        self.assertEqual(contact.email, OLD["email"])
        self.assertEqual(contact.address_en, OLD["address"])
        self.assertEqual(contact.address_ar, "")                      # never invented
        self.assertEqual(contact.hours_short_en, OLD["hours_short_en"])
        self.assertEqual(contact.hours_short_ar, OLD["hours_short_ar"])
        # the numbers and the WhatsApp switch are exactly as they were
        self.assertEqual(contact.whatsapp_number, NUMBERS["whatsapp_number"])
        self.assertEqual(contact.call_number, NUMBERS["call_number"])
        self.assertFalse(contact.whatsapp_enabled)

    def test_no_weekly_schedule_is_invented_from_the_hours_text(self):
        with self.settings(DATA_DIR=Path(self.archive.name)):
            self.start_before()
            apps = self.migrate(LATEST)
        self.assertFalse(apps.get_model("core", "WorkingHours").objects.exists())
        contact = apps.get_model("core", "ContactNumbers").objects.get()
        self.assertIsNone(contact.schedule_changed_at)

    def test_a_value_already_entered_in_the_admin_is_never_overwritten(self):
        with self.settings(DATA_DIR=Path(self.archive.name)):
            apps = self.start_before()
            ContactNumbers = apps.get_model("core", "ContactNumbers")
            ContactNumbers.objects.update(whatsapp_number="971500000001")
            contact = self.forward()
        self.assertEqual(contact.whatsapp_number, "971500000001")

    def test_a_fresh_installation_with_nothing_to_copy_migrates_cleanly(self):
        with self.settings(DATA_DIR=Path(self.archive.name)):
            apps = self.migrate(BEFORE)
            apps.get_model("core", "CompanySettings").objects.all().delete()
            apps.get_model("core", "ContactNumbers").objects.all().delete()
            apps = self.migrate(LATEST)
        self.assertFalse(apps.get_model("core", "ContactNumbers").objects.exists())

    def test_the_company_keeps_what_is_still_its_own(self):
        with self.settings(DATA_DIR=Path(self.archive.name)):
            self.start_before()
            apps = self.migrate(LATEST)
        company = apps.get_model("core", "CompanySettings").objects.get()
        self.assertEqual(company.legal_name, OLD["legal_name"])
        self.assertEqual(company.short_name, OLD["short_name"])
        for gone in ("email", "address", "hours_short_en", "hours_full_en", "phone", "whatsapp"):
            self.assertFalse(any(f.name == gone for f in company._meta.get_fields()), gone)

    # ------------------------------------------------------------------ the archive
    def test_the_columns_that_are_not_copied_are_archived_before_they_are_dropped(self):
        folder = Path(self.archive.name)
        with self.settings(DATA_DIR=folder):
            self.start_before()
            self.migrate(LATEST)
        files = list((folder / "archive").glob("company-contact-columns-*.json"))
        self.assertEqual(len(files), 1)
        payload = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertEqual(payload["table"], "core_companysettings")
        row = payload["rows"][0]
        for column in ("hours_full_en", "hours_full_ar", "phone", "phone_display", "whatsapp"):
            self.assertEqual(row[column], OLD[column])

    def test_migrating_back_and_forward_again_archives_twice_and_keeps_the_first(self):
        """The names carry microseconds for this: both runs land in the same second on a fast machine."""
        folder = Path(self.archive.name)
        with self.settings(DATA_DIR=folder):
            self.start_before()
            self.migrate(LATEST)
            first = next(iter((folder / "archive").glob("company-contact-columns-*.json")))
            kept = first.read_text(encoding="utf-8")
            self.migrate(BEFORE)
            self.migrate(LATEST)                                   # no pause: the same second
        files = sorted((folder / "archive").glob("company-contact-columns-*.json"))
        self.assertEqual(len(files), 2)
        self.assertEqual(first.read_text(encoding="utf-8"), kept)  # the earlier one was not touched
        self.assertEqual(files[-1], max(files, key=lambda f: f.stat().st_mtime))   # newest sorts last

    def test_the_archive_folder_is_not_a_served_path(self):
        from django.conf import settings as live
        folder = Path(live.DATA_DIR) / "archive"
        self.assertFalse(str(folder).startswith(str(Path(live.MEDIA_ROOT))))
        self.assertFalse(str(folder).startswith(str(Path(live.STATIC_ROOT))))

    def test_an_existing_archive_is_never_quietly_replaced(self):
        folder = Path(self.archive.name)
        with self.settings(DATA_DIR=folder):
            self.start_before()
            cleanup = importlib.import_module("core.migrations.0019_companysettings_contact_cleanup")
            fixed = datetime.datetime(2026, 12, 22, 12, 0, tzinfo=datetime.timezone.utc)
            with mock.patch.object(cleanup, "timezone") as clock:
                clock.now.return_value = fixed
                (folder / "archive").mkdir(parents=True, exist_ok=True)
                (folder / "archive" / f"company-contact-columns-{fixed:%Y%m%d-%H%M%S-%f}.json").write_text("{}")
                with self.assertRaises(RuntimeError):
                    self.migrate(LATEST)
            # nothing was dropped: the columns are still there
            apps = self.migrate(BEFORE)
            self.assertEqual(apps.get_model("core", "CompanySettings").objects.get().hours_full_en,
                             OLD["hours_full_en"])

    def test_the_migration_stops_and_drops_nothing_if_the_archive_cannot_be_written(self):
        with self.settings(DATA_DIR=Path(self.archive.name)):
            apps = self.start_before()
            with mock.patch("pathlib.Path.write_text", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    self.migrate(LATEST)
            apps = self.migrate(BEFORE)
            company = apps.get_model("core", "CompanySettings").objects.get()
            self.assertEqual(company.hours_full_en, OLD["hours_full_en"])
            self.assertEqual(company.phone, OLD["phone"])

    # ------------------------------------------------------------------ backwards
    def test_reversing_puts_every_column_back_with_the_value_it_had(self):
        with self.settings(DATA_DIR=Path(self.archive.name)):
            self.start_before()
            self.migrate(LATEST)
            apps = self.migrate(BEFORE)
        company = apps.get_model("core", "CompanySettings").objects.get()
        for column, value in OLD.items():
            self.assertEqual(getattr(company, column), value, column)

    def test_reversing_carries_back_what_was_edited_after_the_move(self):
        with self.settings(DATA_DIR=Path(self.archive.name)):
            self.start_before()
            apps = self.migrate(LATEST)
            apps.get_model("core", "ContactNumbers").objects.update(
                email="new@opalgalaxy.ae", address_en="A new address", hours_short_en="Daily 9 – 5")
            apps = self.migrate(BEFORE)
        company = apps.get_model("core", "CompanySettings").objects.get()
        self.assertEqual(company.email, "new@opalgalaxy.ae")
        self.assertEqual(company.address, "A new address")
        self.assertEqual(company.hours_short_en, "Daily 9 – 5")
        self.assertEqual(company.hours_full_en, OLD["hours_full_en"])   # from the archive

    def test_reversing_without_the_archive_keeps_what_the_settings_still_hold(self):
        folder = Path(self.archive.name)
        with self.settings(DATA_DIR=folder):
            self.start_before()
            self.migrate(LATEST)
            for stale in (folder / "archive").glob("*.json"):
                stale.unlink()                                          # the volume was not restored
            apps = self.migrate(BEFORE)
        company = apps.get_model("core", "CompanySettings").objects.get()
        self.assertEqual(company.email, OLD["email"])                   # still recoverable
        self.assertEqual(company.hours_short_en, OLD["hours_short_en"])
        self.assertEqual(company.hours_full_en, "")                     # only the archived text is lost
        self.assertEqual(company.phone, "")

    def test_the_schedule_and_its_table_go_and_come_back(self):
        with self.settings(DATA_DIR=Path(self.archive.name)):
            self.start_before()
            apps = self.migrate(LATEST)
            WorkingHours = apps.get_model("core", "WorkingHours")
            contact = apps.get_model("core", "ContactNumbers").objects.get()
            WorkingHours.objects.create(settings=contact, weekday=0, is_closed=True)
            self.migrate(BEFORE)
            apps = self.migrate(LATEST)
        self.assertFalse(apps.get_model("core", "WorkingHours").objects.exists())
