"""The one change-password endpoint shared by every Universal project."""
from unittest import mock

from django.contrib.auth.hashers import make_password
from django.db import DatabaseError, OperationalError
from django.test import override_settings

from . import services as s
from .models import IntegrationCustomer, IntegrationLicense, IntegrationProject, IntegrationSession
from .tests import Base

PATH = "auth/change-password"
NEW = "BrandNew#1"


@override_settings(INTEGRATION_ENCRYPTION_KEYS="", INTEGRATION_ENCRYPTION_REQUIRED=False, INTEGRATION_REQUIRE_HTTPS=False,
                   INTEGRATION_PLAINTEXT_PASSWORD_PROJECTS=[])
class PasswordBase(Base):
    """Shared fixture (no tests of its own)."""

    def setUp(self):
        super().setUp()
        self.user, self.pw, _ = self.make_active()
        self.customer = IntegrationCustomer.objects.get(user_id=self.user)

    def change(self, current=None, new=NEW, user=None, **kw):
        return self.call(PATH, {"user_id": user or self.user, "current_password": current or self.pw, "new_password": new}, **kw)

    def other_project(self, uid="935149529"):
        project = IntegrationProject.objects.create(code="GSTR001", name="GSTR", frontend_url="https://g.example", backend_url="https://g.example/api", license_policy="CALENDAR")
        cred, secret = s.issue_credential(project)
        c = IntegrationCustomer.objects.create(project=project, external_customer_id="G-1", name="Kumar", email=self.customer.email, contact_number="9876543210",
                                               serial_number=uid, user_id=uid, password_hash=make_password("Other#Pass1"))
        lic = IntegrationLicense.objects.create(customer=c, license_type="TRIAL", status="ACTIVE")
        return c, lic, {"cid": cred.client_id, "secret": secret}

    def assert_unchanged(self):
        before = self.customer.password_hash
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.password_hash, before)


class ChangePasswordTests(PasswordBase):
    def assert_error(self, r, status, code):
        self.assertEqual((r.status_code, r.data["success"], r.data["code"], r.data["error"]["code"]), (status, False, code, code), r.data)
        self.assertTrue(r.data["message"])

    def test_success_changes_only_the_password(self):
        keep = IntegrationCustomer.objects.values("user_id", "serial_number", "project_id", "email", "active", "license__license_type", "license__status", "license__expires_at").get()
        r = self.change()
        self.assertEqual((r.status_code, r.data["success"], r.data["code"], r.data["message"]), (200, True, "PASSWORD_CHANGED", "Password changed successfully"))
        self.assertEqual((r.data["ok"], r.data["data"]["changed"], r.data["data"]["login_required"]), (True, True, True))
        self.assertEqual(IntegrationCustomer.objects.values(*keep).get(), keep)
        self.customer.refresh_from_db()
        self.assertNotIn(NEW, self.customer.password_hash)
        self.assertEqual(self.call("auth/verify", {"user_id": self.user, "password": NEW}).status_code, 200)
        self.assertEqual(self.call("auth/verify", {"user_id": self.user, "password": self.pw}).status_code, 401)

    def test_wrong_current_password_counts_towards_lockout(self):
        self.assert_error(self.change(current="wrong-one"), 400, "INVALID_CURRENT_PASSWORD")
        self.assert_unchanged()
        self.assertEqual(IntegrationCustomer.objects.get().failed_logins, 1)
        for _ in range(4):
            self.change(current="wrong-one")
        self.assert_error(self.change(), 423, "ACCOUNT_LOCKED")

    def test_validation(self):
        self.assert_error(self.change(new=self.pw), 422, "VALIDATION_ERROR")
        self.assert_error(self.change(new="short"), 422, "VALIDATION_ERROR")
        self.assert_error(self.change(new=123456789), 422, "VALIDATION_ERROR")
        self.assert_error(self.call(PATH, {}), 422, "VALIDATION_ERROR")
        self.assert_unchanged()

    def test_project_authentication_and_mapping(self):
        self.assert_error(self.change(secret="wrong"), 401, "UNAUTHORIZED")
        self.assert_error(self.call(PATH, {"project_code": "GSTR001", "user_id": self.user, "current_password": self.pw, "new_password": NEW}), 403, "PROJECT_MISMATCH")
        self.assert_error(self.change(user="900000000"), 404, "USER_NOT_FOUND")
        _, _, auth = self.other_project()
        r = self.api.post("/api/integrations/v1/" + PATH, {"project_code": "GSTR001", "user_id": self.user, "current_password": self.pw, "new_password": NEW},
                          format="json", HTTP_X_CLIENT_ID=auth["cid"], HTTP_X_CLIENT_SECRET=auth["secret"])
        self.assert_error(r, 404, "USER_NOT_FOUND")  # another project's credentials never reach this account
        self.assert_unchanged()

    def test_inactive_and_unusable_accounts(self):
        IntegrationCustomer.objects.update(active=False)
        self.assert_error(self.change(), 403, "ACCOUNT_INACTIVE")
        IntegrationCustomer.objects.update(active=True, password_hash="")
        self.assert_error(self.change(), 400, "INVALID_NEXUS_ACCOUNT")

    def test_database_failures_change_nothing(self):
        for exc, status, code in ((OperationalError, 503, "NEXUS_UNAVAILABLE"), (DatabaseError, 502, "NEXUS_OPERATION_FAILED")):
            with mock.patch.object(s, "_revoke_all", side_effect=exc("boom")):  # fails after the hash was written: must roll back
                self.assert_error(self.change(), status, code)
            self.assert_unchanged()

    def test_only_this_users_sessions_are_revoked_and_gstr_uses_the_same_endpoint(self):
        self.assertEqual(self.activate(self.user, self.pw, "PC-1").status_code, 200)
        token = "nxt_other"
        other, lic, auth = self.other_project()  # same e-mail, separate account
        IntegrationSession.objects.create(license=lic, token_hash=s._sha(token), device_id="PC-2")
        r = self.change()
        self.assertEqual(r.data["data"]["sessions_revoked"], 1)
        self.assertEqual(IntegrationSession.objects.get(license__customer=self.customer).revoked_reason, "password_changed")
        self.assertEqual(IntegrationSession.objects.get(license=lic).status, "ACTIVE")
        before = other.password_hash
        other.refresh_from_db()
        self.assertEqual(other.password_hash, before)
        r = self.api.post("/api/integrations/v1/" + PATH, {"project_code": "GSTR001", "user_id": other.user_id, "current_password": "Other#Pass1", "new_password": NEW},
                          format="json", HTTP_X_CLIENT_ID=auth["cid"], HTTP_X_CLIENT_SECRET=auth["secret"])
        self.assertEqual((r.status_code, r.data["code"], r.data["data"]["sessions_revoked"]), (200, "PASSWORD_CHANGED", 1))
