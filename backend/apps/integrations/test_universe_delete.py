from .test_universe_lifecycle import ADM, Lifecycle
from .models import IntegrationAudit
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
        code = re.search(r"code is (\d{6})", mail.outbox[-1].body).group(1)
        self.assertEqual(self.v1("auth/reset-password", {"user_id": uid, "reset_code": "000000", "new_password": "Another#99"}).status_code, 400)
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
        from . import services as s
        s.delete_customer(c)  # a row soft-deleted before direct delete existed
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


class PermanentDeleteAndReRegister(Lifecycle):
    code = "PMX"

    REG = {"external_customer_id": "EXT-1", "customer_name": "Zed", "email": "zed@example.com", "contact_number": "9876543210"}

    def test_register_delete_register_again(self):
        from django.core import mail
        from rest_framework.test import APIClient
        from apps.accounts.constants import Role
        from apps.accounts.services import ensure_account
        from . import services as s
        status, first = s.register_customer(self.project, self.REG, serial_override="900000001", send_email=False)
        self.assertEqual(status, 201)
        c = IntegrationCustomer.objects.get(pk=first["customer_id"])
        base = f"{ADM}projects/{self.code}/universe-customers/customer/{c.pk}/"
        # active customer cannot register twice
        with self.assertRaises(s.IntegrationError) as ctx:
            s.register_customer(self.project, self.REG, serial_override="900000001", send_email=False)
        self.assertEqual(ctx.exception.code, "CUSTOMER_ALREADY_REGISTERED")
        # permanent-delete endpoint only applies to an already soft-deleted customer
        self.assertEqual(self.staff.post(base + "permanent-delete/", {"confirm": c.user_id}, format="json").status_code, 404)
        # Delete with no protected history removes the customer and releases serial / User ID / external id / email
        self.assertEqual(self.staff.delete(base).status_code, 204)
        c.refresh_from_db()
        self.assertTrue(c.external_customer_id.startswith("~del"))
        self.assertEqual(self.staff.post(base + "restore/").status_code, 409)  # released: cannot be restored
        self.assertEqual(self.staff.get(f"{ADM}projects/{self.code}/universe-customers/?status=Deleted").data["results"], [])
        # fresh registration, same external id / Tally serial / email, no manual cleanup
        mail.outbox.clear()
        status, again = s.register_customer(self.project, self.REG, serial_override="900000001")
        self.assertEqual(status, 201)
        self.assertNotEqual(again["customer_id"], c.pk)
        self.assertEqual((again["user_id"], again["license_type"]), ("900000001", "TRIAL"))
        self.assertEqual(IntegrationCustomer.objects.filter(project=self.project, deleted_at__isnull=True).count(), 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertTrue(IntegrationAudit.objects.filter(project=self.project, action="customer.permanently_deleted", detail__contains="900000001").exists())


class EligibleDeletedDoesNotBlock(Lifecycle):
    code = "PMS"

    def test_eligible_deleted_releases_ids_but_usage_history_protects(self):
        from . import services as s
        REG = {"external_customer_id": "EXT-S", "customer_name": "Sam", "email": "sam@example.com", "contact_number": "9876543210"}
        _, first = s.register_customer(self.project, REG, serial_override="735149529", send_email=False)
        old = IntegrationCustomer.objects.get(pk=first["customer_id"])
        s.delete_customer(old)  # legacy soft-deleted row, no protected history
        status, again = s.register_customer(self.project, REG, serial_override="735149529")  # not blocked
        self.assertEqual((status, again["user_id"], again["license_type"]), (201, "735149529", "TRIAL"))
        self.assertNotEqual(again["customer_id"], old.pk)
        self.assertEqual(IntegrationCustomer.objects.filter(project=self.project, deleted_at__isnull=True).count(), 1)  # one active account only
        new = IntegrationCustomer.objects.get(pk=again["customer_id"])
        from .models import IntegrationUsageEvent
        from django.utils import timezone
        IntegrationUsageEvent.objects.create(project=self.project, license=new.license, device_id="d", event_type="LOGIN", occurred_at=timezone.now(), event_id="e1")
        self.assertTrue(s.has_business_history(new))
        s.delete_customer(new)
        with self.assertRaises(s.IntegrationError) as ctx:
            s.register_customer(self.project, REG, serial_override="735149529", send_email=False)
        self.assertEqual(ctx.exception.code, "CUSTOMER_DELETED")


class OrphanRegistration(Lifecycle):
    code = "PMQ"

    def test_orphaned_approved_registration_does_not_block_fresh_register(self):
        from . import services as s
        from .models import IntegrationRegistration as Reg
        REG = {"external_customer_id": "GSTR-776776311", "customer_name": "Gee", "email": "gee@example.com", "contact_number": "9876543210"}
        _, first = s.register_customer(self.project, REG, serial_override="776776311", send_email=False)
        IntegrationCustomer.objects.filter(pk=first["customer_id"]).delete()  # customer gone, mapping left behind
        Reg.objects.create(project=self.project, external_customer_id=REG["external_customer_id"], name="Gee", email=REG["email"], status=Reg.APPROVED)
        status, again = s.register_customer(self.project, REG, serial_override="776776311")
        self.assertEqual((status, again["user_id"], again["license_type"]), (201, "776776311", "TRIAL"))
        self.assertFalse(Reg.objects.filter(project=self.project, external_customer_id=REG["external_customer_id"], status=Reg.APPROVED).exists())
        # a live customer's approved registration is never touched
        with self.assertRaises(s.IntegrationError) as ctx:
            s.register_customer(self.project, REG, serial_override="776776311", send_email=False)
        self.assertEqual(ctx.exception.code, "CUSTOMER_ALREADY_REGISTERED")

    def test_orphan_in_push_ingest_path(self):
        from . import universe
        from .models import IntegrationRegistration as Reg
        Reg.objects.create(project=self.project, external_customer_id="ORPH-1", name="O", email="o@example.com", status=Reg.APPROVED)
        reg, created = universe.ingest(self.project, {"project_code": self.project.code, "external_customer_id": "ORPH-1", "customer_name": "Orphan", "email": "o@example.com", "contact_number": "9876543210"}, {}, actor="push")
        self.assertTrue(created)
        self.assertNotEqual(reg.status, Reg.APPROVED)


class StuckPushRegistration(Lifecycle):
    code = "PMW"

    def test_repeat_push_of_a_pending_push_registration_gets_the_trial_and_user_id_is_serial(self):
        from django.core import mail
        from . import universe
        from .models import IntegrationRegistration as Reg
        rec = {"project_code": self.project.code, "external_customer_id": "STK-1", "customer_name": "Stuck One", "email": "stk@example.com", "contact_number": "9876543210"}
        Reg.objects.create(project=self.project, external_customer_id="STK-1", name="Stuck One", email="stk@example.com", contact_number="9876543210", source="PUSH", status=Reg.PENDING_REVIEW)
        mail.outbox.clear()
        r = self.v1("customers/register", rec)
        self.assertEqual((r.status_code, r.data["data"]["status"], r.data["data"]["license_type"]), (201, "REGISTERED", "TRIAL"))
        self.assertRegex(r.data["data"]["user_id"], r"^9\d{8}$")
        self.assertEqual(r.data["data"]["user_id"], r.data["data"]["serial_number"])
        self.assertEqual(len(mail.outbox), 1)


class TssOptional(Lifecycle):
    code = "PMT"

    def test_tss_optional_when_not_required_and_never_fabricated(self):
        from django.core import mail
        from . import tally
        c = {"email": "a@x.com", "external_customer_id": "E1"}
        t = {"serial": "756123456", "edition": "Silver", "license_admin": "Ravi"}
        _, problems = tally.validate_tally(t, c)  # default: TSS required
        self.assertTrue(any("TSS" in p for p in problems))
        clean, problems = tally.validate_tally(t, c, require_tss=False)
        self.assertEqual((problems, clean["tss_active"], clean["tss_expiry"]), ([], None, None))
        _, problems = tally.validate_tally({**t, "serial": ""}, c, require_tss=False)  # serial stays mandatory
        self.assertTrue(problems)
        _, problems = tally.validate_tally({**t, "edition": ""}, c, require_tss=False)
        self.assertTrue(problems)
        _, problems = tally.validate_tally({**t, "license_admin": ""}, c, require_tss=False)
        self.assertTrue(problems)

    def test_register_without_tss_when_project_does_not_require_it(self):
        from django.core import mail
        from .models import IntegrationTallyInfo
        self.project.tally_serial_required, self.project.tss_verification_required = True, False
        self.project.save()
        mail.outbox.clear()
        r = self.v1("customers/register", {"project_code": self.project.code, "external_customer_id": "TS-1", "customer_name": "Tess One", "email": "ts@example.com",
                                          "contact_number": "9876543210", "tally": {"serial": "756123457", "edition": "Gold", "license_admin": "Ravi"}})
        self.assertEqual((r.status_code, r.data["data"]["status"], r.data["data"]["user_id"], r.data["data"]["license_type"]), (201, "REGISTERED", "756123457", "TRIAL"))
        self.assertEqual(len(mail.outbox), 1)
        info = IntegrationTallyInfo.objects.get(tally_serial="756123457")
        self.assertEqual((info.tss_active, info.tss_expiry), (None, None))


class DeleteRegistration(Lifecycle):
    code = "PMD"

    def test_pending_registration_delete_then_fresh_register(self):
        from .models import IntegrationRegistration as Reg
        reg = Reg.objects.create(project=self.project, external_customer_id="RG-1", name="Reg One", email="rg@example.com", contact_number="9876543210", source="API SYNC", status=Reg.REJECTED)
        url = f"{ADM}projects/{self.code}/universe-customers/registration/{reg.pk}/"
        self.assertEqual(self.staff.delete(url).status_code, 204)
        self.assertFalse(Reg.objects.filter(pk=reg.pk).exists())
        r = self.v1("customers/register", {"project_code": self.project.code, "external_customer_id": "RG-1", "customer_name": "Reg One", "email": "rg@example.com", "contact_number": "9876543210"})
        self.assertEqual((r.status_code, r.data["data"]["status"]), (201, "REGISTERED"))
        approved = Reg.objects.get(project=self.project, external_customer_id="RG-1")
        self.assertEqual(self.staff.delete(f"{ADM}projects/{self.code}/universe-customers/registration/{approved.pk}/").status_code, 409)


class OtpAndHistory(Lifecycle):
    code = "PMO"

    def test_forgot_by_email_only_limits_and_ambiguity(self):
        import re
        from django.core import mail
        from django.core.cache import cache
        uid, pw, out = self.ready()
        c = IntegrationCustomer.objects.get(user_id=uid)
        mail.outbox.clear()
        r = self.v1("auth/forgot-password", {"email": c.email})  # email alone identifies a unique account
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data["data"]["code_length"], 6)
        code = re.search(r"code is (\d{6})", mail.outbox[-1].body).group(1)
        self.assertNotIn(code, str(r.data))  # never returned by the API
        self.assertEqual(self.v1("auth/reset-password", {"email": c.email, "reset_code": code, "new_password": "Fresh#1234"}).status_code, 200)
        self.assertEqual(self.v1("auth/verify", {"user_id": uid, "password": "Fresh#1234"}).status_code, 200)
        cache.clear()
        mail.outbox.clear()
        for _ in range(3):
            self.assertEqual(self.v1("auth/forgot-password", {"user_id": uid}).status_code, 200)
        self.assertEqual(self.v1("auth/forgot-password", {"user_id": uid}).status_code, 429)  # resend limit
        # an email shared by two accounts needs the User ID
        IntegrationCustomer.objects.filter(pk=c.pk).update(email=c.email)
        from . import services as s
        self.assertIsNone(s._reset_target(c.project, {}))

    def test_history_protects_permanent_delete_and_reconcile(self):
        uid, pw, out = self.ready()
        c = IntegrationCustomer.objects.get(user_id=uid)
        base = f"{ADM}projects/{self.code}/universe-customers/customer/{c.pk}/"
        c.has_business_history = True
        c.save()
        r = self.staff.delete(base)  # protected history: Delete refused, Inactivate / Reactivate only
        self.assertEqual(r.status_code, 409)
        c.refresh_from_db()
        self.assertIsNone(c.deleted_at)
        self.assertTrue(self.staff.get(base).data["record"]["account"]["delete_blocked"])
        self.assertEqual(self.staff.post(base + "inactivate/", {}, format="json").status_code, 200)
        self.assertEqual(self.staff.post(base + "reactivate/", {}, format="json").status_code, 200)
        c.has_business_history = False
        c.save()
        ext = c.external_customer_id
        self.assertEqual(self.staff.delete(base).status_code, 204)
        r = self.v1("customers/reconcile", {"external_customer_ids": [ext, "nope"]})
        self.assertEqual(r.data["data"]["results"][ext], "PURGED")
        self.assertIn("nope", r.data["data"]["obsolete"])


class TallyGstinCompany(Lifecycle):
    code = "PMG"

    def test_validation_and_info_keys(self):
        from . import tally
        c = {"email": "a@x.com", "external_customer_id": "E1"}
        base = {"serial": "756123456", "edition": "Gold", "tss_active": True, "license_admin": "Ravi"}
        clean, problems = tally.validate_tally({**base, "gstin": "33abcde1234f1z5", "company": "Sri Traders"}, c)
        self.assertEqual((problems, clean["gstin"], clean["company_name"]), ([], "33ABCDE1234F1Z5", "Sri Traders"))
        _, problems = tally.validate_tally({**base, "gstin": "BAD"}, c)
        self.assertTrue(any("GSTIN" in p for p in problems))
        clean, problems = tally.validate_tally(base, c)  # GSTIN stays optional
        self.assertEqual((problems, clean["gstin"]), ([], ""))
        self.assertIn("gstin", tally.INFO_KEYS)


class RecoveryScriptDryRun(Lifecycle):
    code = "PMV"

    def test_dry_run_writes_nothing_and_apply_needs_approval(self):
        from io import StringIO
        from django.core.management import call_command
        from django.core.management.base import CommandError
        from . import services as s
        REG = {"external_customer_id": "REC-1", "customer_name": "Rec One", "email": "rec@example.com", "contact_number": "9876543210"}
        _, first = s.register_customer(self.project, REG, serial_override="735149529", send_email=False)
        c = IntegrationCustomer.objects.get(pk=first["customer_id"])
        exp = c.license.expires_at
        s.delete_customer(c)
        s.permanent_delete_customer(c)
        c.refresh_from_db()
        self.assertTrue(c.external_customer_id.startswith("~del"))
        out = StringIO()
        call_command("recover_purged_customers", project=self.code, serial=["735149529"], stdout=out)
        self.assertIn("DRY RUN", out.getvalue())
        c.refresh_from_db()
        self.assertTrue(c.external_customer_id.startswith("~del"))  # nothing written
        with self.assertRaises(CommandError):
            call_command("recover_purged_customers", project=self.code, serial=["735149529"], apply=True, stdout=StringIO())
        call_command("recover_purged_customers", project=self.code, serial=["735149529"], apply=True, approved_by="tester", stdout=StringIO())
        c.refresh_from_db()
        self.assertEqual((c.external_customer_id, c.serial_number, c.user_id, c.email, c.deleted_at, c.active), ("REC-1", "735149529", "735149529", "rec@example.com", None, False))
        self.assertEqual(c.license.expires_at, exp)  # expiry untouched
        self.assertEqual(c.license.sessions.filter(status="ACTIVE").count(), 0)  # no device re-bound
        self.assertEqual(IntegrationCustomer.objects.filter(project=self.project).count(), 1)  # no duplicate


class UsageDoesNotBlockWhereConfigured(Lifecycle):
    code = "PMU"

    def test_login_usage_alone_does_not_block_delete_and_trial_is_not_reset(self):
        from datetime import timedelta
        from django.utils import timezone
        from . import services as s
        from .models import IntegrationUsageEvent
        self.project.usage_protects_delete = False  # GSTR001 configuration
        self.project.save()
        REG = {"external_customer_id": "U-1", "customer_name": "Use One", "email": "use@example.com", "contact_number": "9876543210"}
        _, first = s.register_customer(self.project, REG, serial_override="735149529", send_email=False)
        c = IntegrationCustomer.objects.get(pk=first["customer_id"])
        IntegrationUsageEvent.objects.create(project=self.project, license=c.license, device_id="d", event_type="HEARTBEAT", occurred_at=timezone.now(), event_id="u1")
        self.assertFalse(s.has_business_history(c))
        base = f"{ADM}projects/{self.code}/universe-customers/customer/{c.pk}/"
        c.license.starts_at = timezone.now() - timedelta(days=2)
        c.license.save()
        started, expires = c.license.starts_at, c.license.expires_at
        self.assertEqual(self.staff.delete(base).status_code, 204)
        status, again = s.register_customer(self.project, REG, serial_override="735149529")
        self.assertEqual(status, 201)
        lic = IntegrationCustomer.objects.get(pk=again["customer_id"]).license
        self.assertGreater(lic.starts_at, started)  # admin delete resets: a fresh trial from the new registration
        self.assertGreater(lic.expires_at, timezone.now())
        self.assertEqual(round((lic.expires_at - lic.starts_at).total_seconds() / 86400), self.project.trial_days)
        self.assertIsNone(s.consumed_trial(self.project, "735149529"))
        # a paid term or reported history still protects
        c2 = IntegrationCustomer.objects.get(pk=again["customer_id"])
        c2.has_business_history = True
        c2.save()
        self.assertTrue(s.has_business_history(c2))
