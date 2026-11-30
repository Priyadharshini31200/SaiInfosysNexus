"""Safe, idempotent migration of legacy tallysl customers into a Universal project (e.g. GSTR001).
Dry-run by default (--execute writes). Preserves User ID (= Tally serial), password hash, name/email/contact, licence type, status,
activation and EXACT expiry. Never issues a trial, sends e-mail, or touches/deletes legacy rows. Re-running skips already migrated customers.
Conflicts (e-mail already used by another customer of the project, serial longer than the Universal field) are reported, never merged."""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.integrations.models import IntegrationCustomer, IntegrationLicense, IntegrationProject
from apps.tallysl.models import TallyCustomer

TYPE = {"TRIAL": "TRIAL", "LICENSED": "ONE_YEAR", "LIFETIME": "LIFETIME"}
STATUS = {"ACTIVE": "ACTIVE", "PENDING": "PENDING_APPROVAL", "INACTIVE": "SUSPENDED", "TRIAL_CANCELLED": "CANCELLED"}


class Command(BaseCommand):
    help = "Migrate tallysl customers to a Universal project without new licences."

    def add_arguments(self, p):
        p.add_argument("--project", required=True, help="Universal project code, e.g. GSTR001")
        p.add_argument("--product", required=True, help="Legacy TallyProduct code, e.g. gstr2tally")
        p.add_argument("--execute", action="store_true")

    def handle(self, *a, **o):
        project = IntegrationProject.objects.filter(code=o["project"]).first()
        if not project:
            raise CommandError(f"Project {o['project']} not found.")
        counts = {"created": 0, "already": 0, "conflict": 0}
        for c in TallyCustomer.objects.filter(product__code=o["product"]).select_related("license").order_by("pk"):
            serial, lic = c.tally_serial, getattr(c, "license", None)
            if IntegrationCustomer.objects.filter(project=project, external_customer_id=f"GSTR-{serial}").exists() or \
               IntegrationCustomer.objects.filter(serial_number=serial).exists():
                counts["already"] += 1; continue
            if len(serial) > 20 or IntegrationCustomer.objects.filter(project=project, email__iexact=c.email).exists() or not lic:
                counts["conflict"] += 1
                self.stdout.write(f"CONFLICT {serial}: " + ("serial too long" if len(serial) > 20 else "no licence" if not lic else "e-mail already used in project"))
                continue
            if not o["execute"]:
                counts["created"] += 1; continue
            with transaction.atomic():
                cust = IntegrationCustomer.objects.create(project=project, external_customer_id=f"GSTR-{serial}", name=c.name, email=c.email,
                    contact_number=c.contact_number, company_name=c.company_name, gstin=c.gstin, serial_number=serial, user_id=serial,
                    password_hash=c.password_hash, must_change_password=c.must_change_password, active=True, welcome_email_status="MIGRATED")
                IntegrationLicense.objects.create(customer=cust, license_type=TYPE.get(lic.license_type, lic.license_type),
                    status=STATUS.get(lic.status, "SUSPENDED"), starts_at=lic.activated_at, expires_at=lic.expires_at, paid=lic.paid, paid_at=lic.paid_at)
            counts["created"] += 1
        self.stdout.write(("EXECUTED " if o["execute"] else "DRY-RUN ") + " ".join(f"{k}={v}" for k, v in counts.items()))
