"""Every customer count of a Universal project agrees: soft-deleted (and permanently deleted / tombstoned) rows are counted nowhere."""
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.constants import Role
from apps.accounts.services import ensure_account

from . import services as s
from .models import IntegrationCustomer, IntegrationLicense, IntegrationProject, IntegrationRegistration

ADM = "/api/integrations/admin/"


class DeletedCustomersAreNotCounted(TestCase):
    def setUp(self):
        self.staff = APIClient()
        self.staff.force_authenticate(ensure_account("countboss", Role.SUPERADMIN, "pw")[0])
        self.a, self.b = self.project("CNTA001"), self.project("CNTB001")
        self.customer(self.a, 1)
        self.customer(self.a, 2)
        s.delete_customer(self.customer(self.a, 3))
        purged = self.customer(self.a, 4)
        s.delete_customer(purged)
        purged.external_customer_id = f"{s.TOMBSTONE}{purged.pk}~{purged.external_customer_id}"
        purged.save(update_fields=["external_customer_id"])
        self.customer(self.b, 5)
        for status in (IntegrationRegistration.PENDING_REVIEW, IntegrationRegistration.REJECTED):  # open counts, rejected does not
            IntegrationRegistration.objects.create(project=self.b, external_customer_id=f"R-{status}", name="Reg", email=f"{status.lower()}@example.com",
                                                   contact_number="9000000000", status=status)

    def project(self, code):
        return IntegrationProject.objects.create(code=code, name=code, frontend_url="https://c.example.com", backend_url="https://c.example.com/api", license_policy="CALENDAR")

    def customer(self, project, n):
        c = IntegrationCustomer.objects.create(project=project, external_customer_id=f"E{n}", name=f"Customer {n}", email=f"c{n}@example.com",
                                               contact_number="9000000000", serial_number=f"90000000{n}", user_id=f"90000000{n}", password_hash="h")
        IntegrationLicense.objects.create(customer=c, license_type="TRIAL", status="ACTIVE", starts_at=timezone.now())
        return c

    def test_every_count_ignores_deleted_customers_and_stays_project_scoped(self):
        hub = {r["code"]: r["customer_count"] for r in self.staff.get(ADM + "universe/hub/").data["results"]}
        self.assertEqual((hub["CNTA001"], hub["CNTB001"]), (2, 2))  # B: one customer + one open registration
        for code, expected in (("CNTA001", 2), ("CNTB001", 2)):
            self.assertEqual(self.staff.get(f"{ADM}projects/{code}/universe-dashboard/").data["stats"]["total_customers"], expected)
            self.assertEqual(self.staff.get(f"{ADM}projects/{code}/universe-customers/").data["results"].__len__(), expected + (code == "CNTB001"))  # list also shows the rejected row
        registry = {p["code"]: p["customers"] for p in self.staff.get(ADM + "projects/").data["projects"]}
        self.assertEqual((registry["CNTA001"], registry["CNTB001"]), (2, 1))
        self.assertEqual(len(self.staff.get(ADM + "projects/CNTA001/customers/").data["customers"]), 2)
        data = self.staff.get(ADM + "dashboard/").data
        per_project = {p["code"]: p["total_customers"] for p in data["projects"]}
        self.assertEqual((per_project["CNTA001"], per_project["CNTB001"]), (2, 1))
        self.assertEqual((data["overall"]["total_unique_customers"], data["overall"]["total_licenses"]), (3, 3))

    def test_counting_deletes_nothing(self):
        self.staff.get(ADM + "universe/hub/")
        self.staff.get(ADM + "dashboard/")
        self.assertEqual(IntegrationCustomer.objects.count(), 5)
