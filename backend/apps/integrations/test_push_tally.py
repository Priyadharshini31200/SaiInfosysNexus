"""Push mode + Tally Required: the Tally details travel in the register payload, so the Tally License Details API is optional; activation of a
push project never runs a pull sync; per-project customer policy flags are editable by a Superadmin. No network, no production data."""
import json
from unittest import mock

from .models import IntegrationApiConfig, IntegrationAudit, IntegrationProject
from .test_pull import CONFIG
from .tests import ADM, Base

TALLY = {"serial": "756123456", "edition": "Gold", "tss_active": True, "license_admin": "Administrator"}
MAPPING = {"external_customer_id": "external_customer_id", "customer_name": "customer_name", "email": "email", "contact_number": "contact_number"}


@mock.patch("apps.integrations.pull.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))])
class PushTallyTests(Base):
    CODE = "PTL001"

    def new_project(self, sync_mode="REALTIME", **cfg):
        r = self.staff.post(ADM + "projects/", {"code": self.CODE, "name": "Push Tally", "frontend_url": "https://pt.example.com",
                                                 "backend_url": "https://pt.example.com/api", "tally_serial_required": True}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        IntegrationProject.objects.filter(code=self.CODE).update(license_policy="CALENDAR")
        put = self.staff.put(f"{ADM}projects/{self.CODE}/api-config/", {**CONFIG, "sync_mode": sync_mode, "field_mapping": MAPPING, "tally_path": "", **cfg}, format="json")
        self.assertEqual(put.status_code, 200, put.data)
        return r.data["credentials"]["client_id"], r.data["credentials"]["api_secret"]

    def check(self, kind, body=None):
        return self.staff.post(f"{ADM}projects/{self.CODE}/validate/{kind}/", body or {}, format="json").data

    def body(self, ext="T-1", email="t1@example.com", tally=None):
        out = {"project_code": self.CODE, "external_customer_id": ext, "customer_name": "Tally Customer", "email": email, "contact_number": "9876500011"}
        if tally is not None:
            out["tally"] = tally
        return out

    def test_push_tally_check_needs_no_tally_path_and_makes_no_outbound_call(self, _dns):
        self.new_project()
        with mock.patch("apps.integrations.pull.requests.request") as http:
            empty = self.check("tally")
            good = self.check("tally", {"sample": json.dumps(self.body(tally=TALLY))})
            bad = self.check("tally", {"sample": json.dumps(self.body(tally={**TALLY, "edition": ""}))})
            no_block = self.check("tally", {"sample": json.dumps(self.body())})
        self.assertFalse(http.called)
        self.assertFalse(empty["ok"])
        self.assertTrue(empty["needs_sample"])
        self.assertNotIn("Enter the Tally License Details API path first", empty["message"])
        self.assertTrue(good["ok"], good)
        self.assertIn("does not prove live delivery", good["message"])
        self.assertFalse(bad["ok"])
        self.assertIn("Edition", bad["message"])
        self.assertFalse(no_block["ok"])

    def test_live_verified_registration_passes_tally_check_and_activates_without_pull(self, _dns):
        cid, secret = self.new_project()
        r = self.call("customers/register", self.body(tally=TALLY), cid=cid, secret=secret)
        self.assertIn(r.status_code, (200, 201, 202), r.data)
        with mock.patch("apps.integrations.pull.requests.request") as http:
            self.check("customer")
            self.check("mapping", {"sample": json.dumps(self.body(ext="T-2", email="t2@example.com"))})
            tally = self.check("tally")
            act = self.staff.post(f"{ADM}projects/{self.CODE}/activate/", {}, format="json")
        self.assertFalse(http.called)
        self.assertTrue(tally["ok"], tally)
        self.assertEqual(act.status_code, 200, act.data)
        self.assertIsNone(act.data["initial_sync"])
        self.assertEqual(IntegrationProject.objects.get(code=self.CODE).status, IntegrationProject.ACTIVE)
        self.assertFalse(IntegrationAudit.objects.filter(project__code=self.CODE, action="sync.initial_failed").exists())

    def test_pending_tally_registration_alone_does_not_pass(self, _dns):
        cid, secret = self.new_project()
        self.call("customers/register", self.body(tally={"serial": "123"}), cid=cid, secret=secret)
        t = self.check("tally")
        self.assertFalse(t["ok"])
        self.assertIn("waiting for Tally verification", t["message"])

    def test_poll_mode_still_requires_the_tally_api_path(self, _dns):
        self.new_project(sync_mode="POLL")
        t = self.check("tally")
        self.assertFalse(t["ok"])
        self.assertIn("Enter the Tally License Details API path first", t["message"])

    def test_push_mode_with_a_tally_path_keeps_the_outbound_check(self, _dns):
        self.new_project(tally_path="/tally")
        with mock.patch("apps.integrations.pull.fetch_tally", return_value=TALLY) as fetch:
            t = self.check("tally", {"sample_id": "T-9"})
        self.assertTrue(fetch.called)
        self.assertTrue(t["ok"], t)

    def test_superadmin_edits_customer_policy_flags_with_audit(self, _dns):
        self.new_project()
        r = self.staff.patch(f"{ADM}projects/{self.CODE}/", {"usage_protects_delete": "false", "allow_shared_email": True}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual((r.data["project"]["usage_protects_delete"], r.data["project"]["allow_shared_email"]), (False, True))
        p = IntegrationProject.objects.get(code=self.CODE)
        self.assertEqual((p.usage_protects_delete, p.allow_shared_email), (False, True))
        actions = set(IntegrationAudit.objects.filter(project=p).values_list("action", flat=True))
        self.assertTrue({"project.usage_protects_delete_changed", "project.allow_shared_email_changed"} <= actions)
        self.assertTrue(IntegrationApiConfig.objects.filter(project=p).exists())  # API settings untouched
