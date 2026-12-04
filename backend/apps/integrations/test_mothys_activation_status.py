"""Mothys Customer List: License Status follows the real activation records, and the list can detect that they changed."""
from datetime import timedelta

from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.constants import Role
from apps.accounts.services import ensure_account

from .models import IntegrationLicense, IntegrationSession
from .tests import ADM, Base

LIST = ADM + "projects/MOTHYS/product-customers/"
SYNC = LIST + "sync/"


class MothysActivationStatus(Base):
    def row(self):
        return self.staff.get(LIST).data["results"][0]

    def version(self):
        r = self.staff.get(SYNC)
        self.assertEqual(r.status_code, 200, getattr(r, "data", None))
        return r.data["version"]

    def test_status_comes_from_activation_records(self):
        user, pw, _ = self.make_active()
        self.assertEqual((self.row()["status"], self.row()["active_device"]), ("not_activated", ""))
        # a login proves the password only: no device session, so the licence is still Not Activated
        self.assertEqual(self.call("auth/verify", {"user_id": user, "password": pw, "device_id": "PC-A"}).status_code, 200)
        self.assertEqual(self.row()["status"], "not_activated")
        self.assertFalse(IntegrationSession.objects.exists())
        before = self.version()
        self.assertEqual(self.activate(user, pw, "PC-A").status_code, 200)
        session = IntegrationSession.objects.get()
        self.assertEqual((session.license.customer.user_id, session.device_id, session.status), (user, "PC-A", "ACTIVE"))
        row = self.row()
        self.assertEqual((row["serial_number"], row["status"], row["active_device"]), (user, "active", "PC-A"))
        self.assertIsNotNone(row["activated_at"])
        self.assertNotEqual(self.version(), before)
        IntegrationLicense.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(self.row()["status"], "expired")

    def test_version_changes_on_expiry_and_device_changes_but_not_on_a_plain_login(self):
        user, pw, _ = self.make_active()
        token = self.activate(user, pw, "PC-A").data["data"]["session_token"]
        first = self.version()
        self.call("auth/verify", {"user_id": user, "password": pw, "device_id": "PC-A"})
        self.call("sessions/introspect", {"session_token": token})
        self.assertEqual(self.version(), first)
        self.call("sessions/logout", {"session_token": token})
        second = self.version()
        self.assertNotEqual(second, first)
        IntegrationLicense.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertNotEqual(self.version(), second)

    def act(self, action, body):
        r = self.staff.post(f"{LIST}{self.row()['id']}/{action}/", body, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        return r.data["customer"]["status"]

    def test_a_licence_applied_by_staff_is_active_without_a_device(self):
        self.make_active()
        self.assertEqual(self.row()["status"], "not_activated")  # the automatic trial alone: nobody applied it
        self.assertEqual(self.act("set-license", {"activation_form": True, "license_type": "CUSTOM", "custom_days": 45, "paid": True}), "active")
        row = self.row()
        self.assertEqual((row["status"], row["license_type"], row["active_device"], row["activated_at"]), ("active", "CUSTOM", "", None))
        IntegrationLicense.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(self.row()["status"], "expired")
        IntegrationLicense.objects.update(expires_at=None, status="CANCELLED")
        self.assertEqual(self.row()["status"], "cancelled")

    def test_extending_a_trial_counts_as_applying_it(self):
        self.make_active()
        self.assertEqual(self.act("extend-trial", {"days": 5}), "active")

    def test_universe_projects_still_need_a_device(self):
        from .models import IntegrationProject
        self.make_active()
        self.act("extend-trial", {"days": 5})
        IntegrationProject.objects.filter(code="MOTHYS").update(license_policy="CALENDAR")
        self.assertEqual(self.row()["status"], "not_activated")

    def test_version_needs_the_project_view_permission(self):
        self.assertEqual(APIClient().get(SYNC).status_code, 401)
        admin, _ = ensure_account("mothysadmin", Role.ADMIN, "pw")
        client = APIClient()
        client.force_authenticate(admin)
        self.assertEqual(client.get(SYNC).status_code, 403)
