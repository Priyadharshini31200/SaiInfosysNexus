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
