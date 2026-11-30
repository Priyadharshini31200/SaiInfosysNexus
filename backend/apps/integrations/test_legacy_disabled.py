from django.conf import settings
from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import Role
from apps.accounts.services import ensure_account
from apps.tallysl.models import TallyProduct


class LegacyGstr2TallyDisabled(TestCase):
    """The hardcoded GSTR2Tally module is switched off by default (LEGACY_GSTR2TALLY_ENABLED): nothing of it executes, its data stays."""

    def test_flag_defaults_off_and_product_hidden(self):
        self.assertFalse(settings.LEGACY_GSTR2TALLY_ENABLED)
        self.assertIn("gstr2tally", settings.LEGACY_DISABLED_PRODUCT_CODES)
        self.assertFalse(TallyProduct.objects.filter(code="gstr2tally").exists())          # hidden from every lookup
        self.assertEqual(TallyProduct._base_manager.filter(code="gstr2tally").count(), 1)  # the seeded row is kept for recovery

    def test_legacy_routes_and_dashboard_do_not_serve_gstr2tally(self):
        client = APIClient()
        client.force_authenticate(ensure_account("legacyoff", Role.SUPERADMIN, "pw")[0])
        self.assertIn(client.get("/api/v1/tally-sl-admin/products/gstr2tally/customers/").status_code, (403, 404))  # never 200
        self.assertIn(client.post("/api/v1/tally-sl/gstr2tally/auth/login/", {}, format="json").status_code, (401, 403, 404))
        from apps.dashboard import usage
        self.assertNotIn("gstr2tally", usage.enabled_projects())
        self.assertIn("prn-auto-print", usage.enabled_projects())  # unrelated projects untouched
