"""Recover customers that were permanently purged (tombstoned: external id '~del<pk>~...', serial/User ID 'X<pk>').

DRY RUN BY DEFAULT: prints exactly what would change and writes nothing. Nothing is applied unless BOTH --apply and --approved-by "<name>" are given.

  python manage.py recover_purged_customers --project GSTR001                 # list every tombstone with its audited original identifiers
  python manage.py recover_purged_customers --project GSTR001 --serial 735149529 --serial 776776311   # dry run for these serials
  python manage.py recover_purged_customers --project GSTR001 --serial 735149529 --apply --approved-by "<name>"   # only after approval

Original identifiers come from the 'customer.permanently_deleted' audit row (detail: external_id= serial= user_id= email=).
What is restored: the same customer row (no duplicate) with its original external id / serial / User ID / email, deleted_at cleared.
What is NOT touched: licence type, start and expiry (never reset); sessions stay REVOKED (no device is re-bound - the customer must sign in and
authorise the device again); the password stays unusable until the customer uses Forgot Password; the licence stays CANCELLED (an admin then
restores it with the normal 'Restore licence' action once the expiry is confirmed). Tally details and the registration row were deleted by the purge and
return through Retry Verification / tally/submit."""
import re

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.integrations import services as s
from apps.integrations.models import IntegrationAudit, IntegrationCustomer, IntegrationProject

DETAIL = re.compile(r"external_id=(?P<ext>.*?) serial=(?P<serial>\S*) user_id=(?P<uid>\S*) email=(?P<email>\S*)$")


class Command(BaseCommand):
    help = "Dry-run (default) recovery of permanently purged customers from the audit trail."

    def add_arguments(self, parser):
        parser.add_argument("--project", required=True)
        parser.add_argument("--serial", action="append", default=[], help="original serial to recover (repeatable); omit to only list")
        parser.add_argument("--audit-id", type=int, action="append", default=[], help="restrict to these customer.permanently_deleted audit ids (e.g. 312 328 339 341)")
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--approved-by", default="")

    def handle(self, *a, **o):
        try:
            project = IntegrationProject.objects.get(code=o["project"])
        except IntegrationProject.DoesNotExist:
            raise CommandError("Unknown project.")
        apply = o["apply"]
        if apply and not o["approved_by"]:
            raise CommandError("--apply requires --approved-by \"<approver>\". Nothing was changed.")
        found = {}
        for c in IntegrationCustomer.objects.select_related("license").filter(project=project, external_customer_id__startswith=s.TOMBSTONE).order_by("pk"):
            q = IntegrationAudit.objects.filter(project=project, action="customer.permanently_deleted", subject=f"X{c.pk}")
            if o["audit_id"]:
                q = q.filter(pk__in=o["audit_id"])
            audit = q.order_by("-id").first()
            if o["audit_id"] and not audit:
                continue
            m = DETAIL.match(audit.detail) if audit else None
            lic = getattr(c, "license", None)
            info = m.groupdict() if m else None
            found[c.pk] = (c, info, lic, audit)
            self.stdout.write(f"tombstone pk={c.pk} audit_id={audit.pk if audit else '?'} serial={c.serial_number} audited_original={info or 'NOT FOUND IN AUDIT'} "
                              f"purged_at={audit.created_at if audit else '?'} by={audit.actor if audit else '?'} "
                              f"licence={(lic.license_type, lic.status, lic.starts_at, lic.expires_at) if lic else None}")
        wanted = o["serial"]
        if not wanted:
            self.stdout.write("No --serial given: listing only.")
            return
        plan = []
        for serial in wanted:
            hits = [(pk, v) for pk, v in found.items() if v[1] and v[1]["serial"] == serial]
            if len(hits) != 1:
                raise CommandError(f"Serial {serial}: expected exactly one audited tombstone, found {len(hits)}. Stopping; nothing changed.")
            pk, (c, info, lic, _a) = hits[0]
            clash = IntegrationCustomer.objects.filter(project=project).exclude(pk=pk).filter(external_customer_id=info["ext"]).exists() or \
                IntegrationCustomer.objects.exclude(pk=pk).filter(serial_number=serial).exists() or IntegrationCustomer.objects.exclude(pk=pk).filter(user_id=info["uid"]).exists()
            if clash:
                raise CommandError(f"Serial {serial}: a live customer already uses these identifiers (a fresh registration exists). Resolve manually; nothing changed.")
            plan.append((c, info, lic))
            self.stdout.write(f"[{'APPLY' if apply else 'DRY RUN'}] pk={c.pk}: external_customer_id {c.external_customer_id!r} -> {info['ext']!r}; serial/user_id {c.serial_number!r} -> {info['serial']!r}/{info['uid']!r}; "
                              f"email -> {info['email']!r}; deleted_at -> NULL; licence kept as-is ({lic.license_type if lic else None}, expires {lic.expires_at if lic else None}); sessions stay revoked; no password set.")
        if not apply:
            self.stdout.write("Dry run only. Nothing was written.")
            return
        with transaction.atomic():
            for c, info, lic in plan:
                c.external_customer_id, c.serial_number, c.user_id, c.email = info["ext"], info["serial"], info["uid"], info["email"]
                c.deleted_at, c.active = None, False  # stays INACTIVE until an admin reviews and reactivates
                c.save(update_fields=["external_customer_id", "serial_number", "user_id", "email", "deleted_at", "active", "updated_at"])
                s.audit(project, "customer.recovered_from_purge", info["serial"], actor=f"recovery:{o['approved_by']}", detail=f"pk={c.pk}; licence/expiry untouched; sessions stay revoked")
        self.stdout.write("Applied.")
