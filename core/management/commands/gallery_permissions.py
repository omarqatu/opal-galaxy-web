"""Create the gallery's two groups and give them exactly their permissions.

Dry run by default: it says what it would change and changes nothing. ``--apply`` is required
before a single row is written, because this command grants access to a live site and a
command that edits permissions the moment it is run is a command somebody will run by accident.

Idempotent in both directions. Running it twice changes nothing the second time, and running
it after someone has widened a group by hand narrows that group back to this list -- a group
named here is defined here, not merely topped up. Groups it does not name are never touched.
"""
from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.models import field_gallery_collection
from core.permissions import ROLES, WITHHELD_PAGE_PERMISSIONS


class Command(BaseCommand):
    help = ("Create the gallery editor and publisher groups and set their permissions. "
            "Dry run unless --apply is given.")

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true",
                            help="Actually write the changes. Without it nothing is written.")
        parser.add_argument("--gallery-slug", default="gallery",
                            help="Slug of the gallery page the albums live under.")

    def handle(self, *args, **options):
        apply = options["apply"]
        plan = self.plan(options["gallery_slug"])

        for line in plan["lines"]:
            self.stdout.write(line)
        if not plan["changes"]:
            self.stdout.write(self.style.SUCCESS("\nNothing to change."))
            return

        if not apply:
            self.stdout.write(self.style.WARNING(
                f"\nDry run: {plan['changes']} change(s) NOT written. Re-run with --apply."))
            return

        with transaction.atomic():
            self.apply(plan)
        self.stdout.write(self.style.SUCCESS(f"\nApplied {plan['changes']} change(s)."))

    # ------------------------------------------------------------------ plan
    def plan(self, gallery_slug):
        """Work out every change without making any, so a dry run and a real run agree."""
        from wagtail.models import GroupCollectionPermission, GroupPagePermission, Page

        gallery = Page.objects.filter(slug=gallery_slug).first()
        if gallery is None:
            raise CommandError(
                f"No page with slug {gallery_slug!r}. Pass --gallery-slug, or create the "
                f"gallery page first: the groups' page permissions hang off it.")
        collection = field_gallery_collection()
        if collection is None:
            raise CommandError(
                "The Field gallery image collection does not exist yet. It is created the "
                "first time a photograph is uploaded; create it in Settings -> Collections, "
                "or upload one photograph, then run this again.")

        lines, changes, actions = [], 0, []
        lines.append(f"Gallery page: {gallery.title!r} (id {gallery.pk})")
        lines.append(f"Image collection: {collection.name!r}")
        lines.append(f"Never granted on the gallery page: {', '.join(WITHHELD_PAGE_PERMISSIONS)}")

        for role in ROLES:
            lines.append(f"\n{role.name} — {role.description}")
            group = Group.objects.filter(name=role.name).first()
            if group is None:
                lines.append(self.style.WARNING("  + create group"))
                changes += 1
                actions.append(("group", role.name))

            wanted = {self.permission(app, code) for app, code in role.model_permissions}
            held = set(group.permissions.all()) if group else set()
            for each in sorted(wanted - held, key=str):
                lines.append(self.style.WARNING(f"  + permission  {each.content_type.app_label}.{each.codename}"))
                changes += 1
            for each in sorted(held - wanted, key=str):
                lines.append(self.style.WARNING(f"  - permission  {each.content_type.app_label}.{each.codename}"))
                changes += 1

            held_pages = (set(GroupPagePermission.objects
                              .filter(group=group, page=gallery)
                              .values_list("permission__codename", flat=True)) if group else set())
            wanted_pages = {f"{verb}_page" for verb in role.page_permissions}
            for each in sorted(wanted_pages - held_pages):
                lines.append(self.style.WARNING(f"  + on the gallery page  {each}"))
                changes += 1
            for each in sorted(held_pages - wanted_pages):
                lines.append(self.style.WARNING(f"  - on the gallery page  {each}"))
                changes += 1

            held_coll = (set(GroupCollectionPermission.objects
                             .filter(group=group, collection=collection)
                             .values_list("permission__codename", flat=True)) if group else set())
            wanted_coll = set(role.collection_permissions)
            for each in sorted(wanted_coll - held_coll):
                lines.append(self.style.WARNING(f"  + on the image collection  {each}"))
                changes += 1
            for each in sorted(held_coll - wanted_coll):
                lines.append(self.style.WARNING(f"  - on the image collection  {each}"))
                changes += 1

            if not (wanted ^ held or wanted_pages ^ held_pages or wanted_coll ^ held_coll) and group:
                lines.append("  (already correct)")

        return {"lines": lines, "changes": changes, "gallery": gallery, "collection": collection}

    # ----------------------------------------------------------------- apply
    def apply(self, plan):
        from wagtail.models import GroupCollectionPermission, GroupPagePermission

        gallery, collection = plan["gallery"], plan["collection"]
        for role in ROLES:
            group, _ = Group.objects.get_or_create(name=role.name)
            group.permissions.set([self.permission(app, code) for app, code in role.model_permissions])

            GroupPagePermission.objects.filter(group=group, page=gallery).delete()
            for verb in role.page_permissions:
                GroupPagePermission.objects.create(
                    group=group, page=gallery,
                    permission=self.permission("wagtailcore", f"{verb}_page"))

            GroupCollectionPermission.objects.filter(group=group, collection=collection).delete()
            for codename in role.collection_permissions:
                GroupCollectionPermission.objects.create(
                    group=group, collection=collection,
                    permission=self.permission("wagtailimages", codename))

    @staticmethod
    def permission(app_label, codename):
        try:
            return Permission.objects.get(content_type__app_label=app_label, codename=codename)
        except Permission.DoesNotExist:
            raise CommandError(f"No permission {app_label}.{codename}. Are migrations up to date?")
