from .test_universe_lifecycle import ADM, Lifecycle
from .models import IntegrationCustomer, IntegrationSession


class SafeDeleteAndLookup(Lifecycle):
    code = "PMD"

    def test_delete_revokes_hides_and_lookup_tolerates_prefix(self):
        uid, pw, out = self.ready()
        c = IntegrationCustomer.objects.get(user_id=uid)
        base = f"{ADM}projects/{self.code}/universe-customers/customer/{c.pk}/"
        # GSTR-{serial} style id resolves to the same customer
        ext = f"GSTR-{c.serial_number}"
        self.assertEqual(self.v1("licenses/validate", {"external_customer_id": ext}).status_code, 200)
        self.assertEqual(self.staff.post(base + "expire/").status_code, 200)
        self.assertEqual(self.v1("licenses/validate", {"user_id": uid}).data["data"]["state"], "EXPIRED")
        self.assertEqual(self.staff.post(base + "cancel/").status_code, 200)
        self.assertEqual(self.v1("licenses/validate", {"user_id": uid}).data["data"]["state"], "CANCELLED")
        self.assertEqual(self.staff.delete(base).status_code, 204)
        c.refresh_from_db()
        self.assertIsNotNone(c.deleted_at)
        self.assertFalse(IntegrationSession.objects.filter(license__customer=c, status="ACTIVE").exists())
        self.assertEqual(self.v1("licenses/validate", {"user_id": uid}).status_code, 404)
        self.assertEqual(self.v1("auth/verify", {"user_id": uid, "password": pw}).status_code, 401)
        ids = [r["id"] for r in self.staff.get(f"{ADM}projects/{self.code}/universe-customers/").data["results"] if r["kind"] == "customer"]
        self.assertNotIn(c.pk, ids)


class ForgotReset(Lifecycle):
    code = "PMF"

    def test_forgot_and_reset(self):
        from django.core import mail
        uid, pw, out = self.ready()
        c = IntegrationCustomer.objects.get(user_id=uid)
        mail.outbox.clear()
        self.assertEqual(self.v1("auth/forgot-password", {"user_id": uid, "email": "nobody@x.com"}).status_code, 200)
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(self.v1("auth/forgot-password", {"user_id": uid, "email": c.email}).status_code, 200)
        import re
        code = re.search(r"code is (\d{9})", mail.outbox[-1].body).group(1)
        self.assertEqual(self.v1("auth/reset-password", {"user_id": uid, "reset_code": "000000000", "new_password": "Another#99"}).status_code, 400)
        self.assertEqual(self.v1("auth/reset-password", {"user_id": uid, "reset_code": code, "new_password": "Another#99"}).status_code, 200)
        self.assertEqual(self.v1("auth/verify", {"user_id": uid, "password": "Another#99"}).status_code, 200)
        self.assertEqual(self.v1("auth/reset-password", {"user_id": uid, "reset_code": code, "new_password": "Third#999"}).status_code, 400)


class Restore(Lifecycle):
    code = "PMR"

    def test_restore(self):
        from django.core import mail
        uid, pw, out = self.ready()
        c = IntegrationCustomer.objects.get(user_id=uid)
        base = f"{ADM}projects/{self.code}/universe-customers/customer/{c.pk}/"
        self.staff.delete(base)
        exp = c.license.expires_at
        lst = self.staff.get(f"{ADM}projects/{self.code}/universe-customers/?status=Deleted").data["results"]
        self.assertEqual([r["id"] for r in lst], [c.pk])
        mail.outbox.clear()
        r = self.staff.post(base + "restore/")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertIn("Temporary Password", mail.outbox[-1].body)
        c.refresh_from_db()
        self.assertIsNone(c.deleted_at)
        self.assertFalse(c.active)
        self.assertEqual(c.user_id, uid)
        self.assertEqual(c.license.expires_at, exp)
        self.assertEqual(IntegrationCustomer.objects.filter(project=self.project).count(), 1)
        self.assertEqual(self.v1("licenses/validate", {"user_id": uid}).data["data"]["state"], "INACTIVE")
        self.assertEqual(self.staff.post(base + "restore/").status_code, 404)


class RestoreLicense(Lifecycle):
    code = "PML"

    def test_restore_license_keeps_validity_and_password(self):
        uid, pw, out = self.ready()
        c = IntegrationCustomer.objects.get(user_id=uid)
        base = f"{ADM}projects/{self.code}/universe-customers/customer/{c.pk}/"
        exp = c.license.expires_at
        self.staff.post(base + "cancel/")
        self.assertEqual(self.staff.post(base + "restore-license/").status_code, 200)
        c.refresh_from_db()
        self.assertEqual(c.license.expires_at, exp)
        d = self.v1("auth/verify", {"user_id": uid, "password": pw}).data["data"]
        self.assertTrue(d["authorized"])
        self.assertFalse(d["must_change_password"])
        self.staff.post(base + "expire/")
        self.assertEqual(self.staff.post(base + "restore-license/").status_code, 409)
