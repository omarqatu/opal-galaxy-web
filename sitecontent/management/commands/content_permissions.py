"""Create the three Content MCP groups and set their model permissions.

Dry run by default: it prints every addition and removal and writes nothing. ``--apply`` is
required to write. Groups it does not name are never touched; no user is ever added to or removed
from any group; ``restore_content`` is never granted (an administrator grants it to named people).

Within the three named groups the command is authoritative for **model** permissions: running it
after someone widened a group by hand narrows that group back to this list, and says so first.
"""
from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand
from django.db import transaction

from sitecontent.permissions import NEVER_GRANTED, ROLES


class Command(BaseCommand):
    help = "Create the Content viewers/editors/publishers groups. Dry run unless --apply."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true",
                            help="Actually write the changes. Without it nothing is written.")

    def handle(self, *args, **options):
        plan, changes = self.plan()
        for line in plan:
            self.stdout.write(line)
        if not changes:
            self.stdout.write(self.style.SUCCESS("\nNothing to change."))
            return
        if not options["apply"]:
            self.stdout.write(self.style.WARNING(
                f"\nDry run: {len(changes)} change(s) NOT written. Re-run with --apply."))
            return
        with transaction.atomic():
            for action, group_name, perm in changes:
                group, _ = Group.objects.get_or_create(name=group_name)
                if action == "create":
                    continue
                if action == "add":
                    group.permissions.add(perm)
                else:
                    group.permissions.remove(perm)
        self.stdout.write(self.style.SUCCESS(f"\nApplied {len(changes)} change(s)."))

    def plan(self):
        lines, changes = [], []
        never = {f"{a}.{c}" for a, c in NEVER_GRANTED}
        for role in ROLES:
            group = Group.objects.filter(name=role.name).first()
            lines.append(f"\n{role.name}: {role.description}")
            if group is None:
                lines.append("  + create group")
                changes.append(("create", role.name, None))
            wanted = {}
            for app_label, codename in role.model_permissions:
                perm = Permission.objects.filter(content_type__app_label=app_label,
                                                 codename=codename).first()
                if perm is None:
                    lines.append(f"  ! permission {app_label}.{codename} does not exist (migrate "
                                 "first); skipped")
                    continue
                assert f"{app_label}.{codename}" not in never
                wanted[perm.pk] = perm
            have = {p.pk: p for p in group.permissions.select_related("content_type")} \
                if group else {}
            for pk, perm in wanted.items():
                if pk not in have:
                    lines.append(f"  + {perm.content_type.app_label}.{perm.codename}")
                    changes.append(("add", role.name, perm))
            for pk, perm in have.items():
                if pk not in wanted:
                    lines.append(f"  - {perm.content_type.app_label}.{perm.codename} (not in "
                                 "this role)")
                    changes.append(("remove", role.name, perm))
        lines.append("\nUsers are never added to or removed from groups by this command. "
                     "sitecontent.restore_content is never granted by it.")
        return lines, changes
