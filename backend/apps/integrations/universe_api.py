"""UNIVERSE, customer-centric API. One dynamic implementation for every UNIVERSE project (no per-project code):

    GET  /integrations/admin/universe/projects/                       sidebar registry (permission-aware)
    GET  /integrations/admin/universe/cards/                          Overall Dashboard project cards + licence rows for the six tiles
    GET  /integrations/admin/projects/<code>/universe-dashboard/      Speed / Normal / New / One-Time + Total / Last 7 Days / Pending / Transfers
    GET  /integrations/admin/projects/<code>/universe-customers/      Customers list (registrations + approved customers)
    GET|PATCH /.../universe-customers/<kind>/<id>/                    customer popup data / edit      (kind = registration | customer)
    POST /.../universe-customers/<kind>/<id>/<action>/                approve, hold, reject, retry-tally, extend-trial, renew, set-license, ...

Every endpoint is project-scoped (ProductAccess: Superadmin, or an Admin with the explicit grant for THAT project) and read-only for aggregation."""
import json
import re
import uuid
from datetime import timedelta

from django.contrib.auth.hashers import make_password
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.response import Response

from apps.accounts.constants import Role
from apps.accounts.permissions import get_role, user_can

from . import pull, services as s, tally, universe, usage, usage_reports
from .admin_views import AdminView
from .models import (IntegrationActivationKey, IntegrationAudit, IntegrationCustomer, IntegrationLicense, IntegrationProject, IntegrationRegistration,
                     IntegrationRenewal, IntegrationSession, IntegrationTallyInfo, IntegrationUsageEvent)
from .product_views import ProductView
from .services import IntegrationError
from .project_access import project_actions

Reg = IntegrationRegistration
IST = timezone.get_fixed_timezone(330)
STATUS_LABEL = {"pending": "Pending Approval", "not_activated": "Pending Activation", "active": "Active", "expired": "Expired", "cancelled": "Cancelled", "inactive": "Suspended"}
REG_LABEL = {Reg.PENDING_REVIEW: "Pending Review", Reg.PENDING_TALLY: "Pending Tally Verification", Reg.HELD: "On Hold", Reg.REJECTED: "Rejected"}
TYPE_LABEL = {"TRIAL": "Trial", "ONE_YEAR": "Yearly", "LIFETIME": "Lifetime", "CUSTOM": "Custom"}
CATEGORIES = ("speed", "normal", "new", "one_time", "not_used")


def universe_projects(user=None):
    """UNIVERSE projects (calendar-year / review lifecycle) visible to `user`: Superadmin all; Admin only with a grant on that project."""
    out = []
    for p in IntegrationProject.objects.filter(license_policy="CALENDAR").order_by("name"):
        if user is not None and get_role(user) != Role.SUPERADMIN:
            if not (user_can(user, p.code, "view") or user_can(user, f"{p.code}:dashboard", "view") or any(project_actions(user, p).values())):
                continue
        out.append(p)
    return out


def _can(user, code, module_suffix, action):
    return get_role(user) == Role.SUPERADMIN or user_can(user, f"{code}{module_suffix}", action)


def _remaining(expires_at, now=None):
    if not expires_at:
        return None
    now = now or timezone.now()
    return (expires_at.astimezone(IST).date() - now.astimezone(IST).date()).days


def telemetry(project, rows=None):
    """Is activity telemetry present? Classification counts that need it are reported as unavailable (null), never as a misleading 0."""
    if not project.usage_tracking:
        return {"available": False, "reason": "Usage tracking is switched off for this project."}
    has_events = IntegrationUsageEvent.objects.filter(project=project, event_type__in=s.ACTIVITY_EVENTS).exists()
    if not has_events and IntegrationCustomer.objects.filter(project=project).exists():
        return {"available": False, "reason": "No activity events have been received from this project yet. The project backend must send usage events (app open, login, heartbeat)."}
    return {"available": True, "reason": ""}


def legacy_project_rows(user):
    rows = []
    for project in IntegrationProject.objects.exclude(license_policy="CALENDAR"):
        dashboard = _can(user, project.code, ":dashboard", "view")
        customers = _can(user, project.code, "", "view")
        if dashboard or customers:
            rows.append({"code": project.code, "name": project.name, "can": {"dashboard": dashboard, "customers": customers}})
    return rows


# ------------------------------------------------------------------ registry for the sidebar / overall dashboard
class UniverseProjectsView(AdminView):
    permission_classes = []

    def check_permissions(self, request):
        if get_role(request.user) not in (Role.SUPERADMIN, Role.ADMIN):
            self.permission_denied(request)

    def get(self, request):
        rows = []
        for p in universe_projects(request.user):
            rows.append({"code": p.code, "name": p.name, "status": p.status, "enabled": p.enabled, "tally_required": p.tally_serial_required,
                         "can": {"dashboard": _can(request.user, p.code, ":dashboard", "view"), "customers": _can(request.user, p.code, "", "view"),
                                 "approve": _can(request.user, p.code, "", "approve"), "edit": _can(request.user, p.code, "", "edit"),
                                 "integration": project_actions(request.user, p)["configure"]}})
        return Response({"projects": rows, "legacy": legacy_project_rows(request.user)})


class UniverseCardsView(UniverseProjectsView):
    """Overall Dashboard: one Used / Not Used / Expire card per APPROVED (integration ACTIVE) and enabled UNIVERSE project, plus the licence rows the six
    existing tiles aggregate (same identity rule as the legacy products: one person = one e-mail address). Read-only."""

    def get(self, request):
        now = timezone.now()
        cards, rows = [], []
        for p in universe_projects(request.user):
            # every enabled, non-archived UNIVERSE project gets a card (SETUP_PENDING included); whether it is SHOWN is decided only by
            # Dashboard Visibility (Configuration / the project's gear), never by the integration-setup status
            if p.status in ("ARCHIVED", IntegrationProject.DISABLED) or not p.enabled:
                continue
            if get_role(request.user) != Role.SUPERADMIN and not _can(request.user, p.code, ":dashboard", "view"):
                continue
            tele = telemetry(p)
            stats = usage.project_stats(p, now)
            card = {"code": p.code, "label": p.name, "kind": "universe", "available": p.usage_tracking, "used": stats["used"], "not_used": stats["not_used"], "expired": stats["expired"]}
            if not p.usage_tracking:
                card.update(available=False, message=f"{p.name}: usage tracking is switched off.")
            elif not tele["available"]:
                card.update(complete=False, note=tele["reason"])
            cards.append(card)
            for r in usage.customer_rows(p, now):
                rows.append({"project": p.code, "email": r["email"], "state": "active" if r["status"] in ("active", "not_activated") else r["status"] if r["status"] in ("expired",) else "other",
                             "trial": r["license_type"] == "TRIAL", "expiry": r["expires_at"] if r["license_type"] != "LIFETIME" else None})
            for reg in Reg.objects.filter(project=p, status__in=[Reg.PENDING_REVIEW, Reg.PENDING_TALLY, Reg.HELD]):
                rows.append({"project": p.code, "email": reg.email, "state": "pending", "trial": False, "expiry": None})
        return Response({"cards": cards, "rows": rows})


# ------------------------------------------------------------------ project dashboard (GSTR-style)
class UniverseDashboardView(ProductView):
    def required(self, request, code):
        return [(f"{code}:dashboard", "view")]

    def get(self, request, code):
        p = self.project(code)
        if p.license_policy != "CALENDAR":
            raise NotFound("This is not a UNIVERSE project.")
        now = timezone.now()
        rows = usage.customer_rows(p, now)
        tele = telemetry(p)
        open_regs = Reg.objects.filter(project=p, status__in=[Reg.PENDING_REVIEW, Reg.PENDING_TALLY, Reg.HELD])
        week = now - timedelta(days=7)

        def count(cat):
            if cat == "new":  # needs only the registration date: always reliable
                return sum(1 for r in rows if r["usage_category"] == "new")
            return sum(1 for r in rows if r["usage_category"] == cat) if tele["available"] else None

        cards = [{"key": k, "label": label, "count": count(k), "available": k == "new" or tele["available"]}
                 for k, label in (("speed", "Speed User"), ("normal", "Normal User"), ("new", "New User"), ("one_time", "One-Time User"))]
        transfers = IntegrationUsageEvent.objects.filter(project=p, event_type="DEVICE_TRANSFER", occurred_at__gte=week, license__customer__deleted_at__isnull=True)  # deleted customers are hidden everywhere
        total = len(rows) + open_regs.count()
        last7 = sum(1 for r in rows if r["created_at"] >= week) + open_regs.filter(created_at__gte=week).count()
        return Response({
            "project": {"code": p.code, "name": p.name, "status": p.status, "tally_required": p.tally_serial_required},
            "cards": cards,
            "stats": {"total_customers": total, "last_7_days": last7, "pending_activation": open_regs.count(), "recent_device_transfers": transfers.count(),
                      "used": sum(r["used"] for r in rows) if tele["available"] else None,
                      "not_used": sum(not r["used"] for r in rows) if tele["available"] else None,
                      "expired": sum(r["status"] == "expired" for r in rows),
                      "last_used": max((r["last_opened"] for r in rows if r["last_opened"]), default=None)},
            "telemetry": tele,
            "recent_transfers": usage_reports.device_transfer_history(p, {"from": (now - timedelta(days=7)).astimezone(IST).date().isoformat()})["results"][:10],
            "rules": {**p.rules, "note": "New = registered within new_days. Speed = active on >= speed_min_days different days in the last 30 days. One-Time = active on exactly one day, ever. "
                                           "Normal = every other customer with activity. Not Used = no activity. A customer is in at most one class (New wins)."},
            "definitions": {"total_customers": "Approved customers + registrations awaiting a decision (rejected ones excluded).",
                            "last_7_days": "Customers / registrations received in the last 7 days.",
                            "pending_activation": "Registrations awaiting Review, Tally Verification or a decision (no licence yet).",
                            "recent_device_transfers": "Confirmed device transfers in the last 7 days."},
        })


# ------------------------------------------------------------------ customers list
def _reg_row(reg):
    return {"kind": "registration", "id": reg.pk, "name": reg.name, "company_name": reg.company_name, "email": reg.email, "contact_number": reg.contact_number,
            "project": reg.project.name, "user_id": json.loads(reg.tally_payload or "{}").get("serial") if reg.project.tally_serial_required and reg.status == Reg.PENDING_REVIEW else "",
            "license_type": "", "expires_at": None, "status": REG_LABEL.get(reg.status, reg.status), "status_key": reg.status, "usage_category": None,
            "registered_at": reg.created_at}


LEGACY_TYPE = {"TRIAL": "Trial", "ONE_YEAR": "Yearly", "LICENSED": "Lifetime"}


def legacy_rows(project, now):
    """READ-ONLY rows for the legacy product mapped to this UNIVERSE project (settings.UNIVERSE_LEGACY_PROJECT_MAP). Nothing is copied or changed.
    Legacy customers whose e-mail or User ID already exists as a Universal customer of the project are not repeated."""
    from django.conf import settings
    from apps.registrations.models import ProjectCustomer
    legacy_code = (getattr(settings, "UNIVERSE_LEGACY_PROJECT_MAP", {}) or {}).get(project.code)
    if legacy_code in getattr(settings, "LEGACY_DISABLED_PRODUCT_CODES", []):
        return []   # hardcoded module disabled: Universal records only
    if not legacy_code:
        return []
    known_email = {e.lower() for e in IntegrationCustomer.objects.filter(project=project).values_list("email", flat=True)}
    known_uid = set(IntegrationCustomer.objects.filter(project=project).values_list("user_id", flat=True))
    out = []
    for c in ProjectCustomer.objects.filter(project=legacy_code):
        if (c.email and c.email.lower() in known_email) or c.user_id in known_uid:
            continue
        if c.status == ProjectCustomer.TRIAL_CANCELLED:
            status = "Cancelled"
        elif c.status == ProjectCustomer.INACTIVE:
            status = "Suspended"
        elif c.expires_at and c.expires_at <= now:
            status = "Expired"
        else:
            status = "Active"
        out.append({"kind": "legacy", "id": c.pk, "name": c.name, "company_name": c.company_name, "email": c.email, "contact_number": c.contact_number, "project": project.name,
                    "user_id": c.serial_number or c.user_id, "license_type": LEGACY_TYPE.get(c.license_type, c.license_type), "expires_at": c.expires_at, "status": status,
                    "status_key": status.lower(), "usage_category": None, "used": False, "registered_at": c.created_at, "source": "Legacy", "last_sync_at": None, "read_only": True})
    return out


TALLYSL_TYPE = {"TRIAL": "Trial", "LICENSED": "Yearly", "LIFETIME": "Lifetime"}


def tallysl_rows(project, now):
    """READ-ONLY rows from the real GSTR2Tally registry (TallyCustomer + TallyLicense) for the product mapped to this project.
    Identity = Tally serial (customers sharing an e-mail stay separate). Nothing is created or changed: no trial, no approval, no licence."""
    from django.conf import settings
    from apps.tallysl.models import TallyCustomer, TallyLicense
    code = (getattr(settings, "UNIVERSE_LEGACY_PROJECT_MAP", {}) or {}).get(project.code)
    if not code:
        return []
    known = set(IntegrationCustomer.objects.filter(project=project).values_list("user_id", flat=True))
    out = []
    for c in TallyCustomer.objects.filter(product__code=code).select_related("license").order_by("pk"):
        if c.tally_serial in known:
            continue
        lic = getattr(c, "license", None)
        if lic is None:
            status = "Pending Approval"
        elif lic.status == TallyLicense.TRIAL_CANCELLED:
            status = "Cancelled"
        elif lic.status == TallyLicense.INACTIVE:
            status = "Suspended"
        elif lic.status == TallyLicense.PENDING:
            status = "Pending Activation"
        elif lic.expires_at and lic.expires_at <= now:
            status = "Expired"
        else:
            status = "Active"
        out.append({"kind": "tallysl", "id": c.pk, "name": c.name, "company_name": c.company_name, "email": c.email, "contact_number": c.contact_number, "project": project.name,
                    "user_id": c.tally_serial, "license_type": {"TRIAL": "Trial", "LICENSED": "Yearly", "LIFETIME": "Lifetime"}.get(lic.license_type, lic.license_type) if lic else "", "expires_at": lic.expires_at if lic else None,
                    "activated_at": lic.activated_at if lic else None, "status": status, "status_key": status.lower().replace(" ", "_"), "usage_category": None, "used": False,
                    "registered_at": c.registered_at, "source": "GSTR2Tally", "last_sync_at": None, "read_only": True})
    return out


class UniverseCustomerListView(ProductView):
    def required(self, request, code):
        return [(code, "view")]

    def get(self, request, code):
        p = self.project(code)
        q = request.query_params
        now = timezone.now()
        companies = dict(IntegrationCustomer.objects.filter(project=p, deleted_at__isnull=True).values_list("pk", "company_name"))
        rows = [_reg_row(r) for r in Reg.objects.select_related("project").filter(project=p).exclude(status=Reg.APPROVED)]
        for r in usage.customer_rows(p, now):
            rows.append({"kind": "customer", "id": r["id"], "name": r["name"], "company_name": companies.get(r["id"], ""), "email": r["email"], "contact_number": r["contact_number"],
                         "project": p.name, "user_id": r["user_id"], "license_type": TYPE_LABEL.get(r["license_type"], r["license_type"]), "expires_at": r["expires_at"],
                         "status": STATUS_LABEL.get(r["status"], r["status"]), "status_key": r["status"], "usage_category": r["usage_category"] or ("not_used" if not r["used"] else None),
                         "used": bool(r["used"]), "registered_at": r["created_at"]})
        for r in rows:
            r.setdefault("source", "Universal")
            r.setdefault("last_sync_at", p.last_sync_at)
        if q.get("status") == "Deleted":  # soft-deleted customers (restorable); never mixed into the normal list
            dl = []
            for c in IntegrationCustomer.objects.select_related("license").filter(project=p, deleted_at__isnull=False).exclude(external_customer_id__startswith=s.TOMBSTONE):
                lic = getattr(c, "license", None)
                dl.append({"kind": "deleted", "id": c.pk, "name": c.name, "company_name": c.company_name, "email": c.email, "contact_number": c.contact_number, "project": p.name,
                           "user_id": c.user_id, "license_type": TYPE_LABEL.get(lic.license_type, lic.license_type) if lic else "", "expires_at": lic.expires_at if lic else None,
                           "status": "Deleted", "status_key": "deleted", "usage_category": None, "used": False, "registered_at": c.deleted_at, "source": "Universal", "last_sync_at": None, "read_only": True})
            return Response({"total": len(dl), "page": 1, "page_size": len(dl) or 25, "results": dl, "statuses": ["Deleted"],
                             "project": {"code": p.code, "name": p.name, "tally_required": p.tally_serial_required, "manual": p.registration_method == "MANUAL"}})
        real = tallysl_rows(p, now)
        serials = {r["user_id"] for r in real}
        rows += real + [r for r in legacy_rows(p, now) if r["user_id"] not in serials]   # one row per Tally serial
        needle = (q.get("search") or "").strip().lower()
        if needle:
            rows = [r for r in rows if needle in " ".join(str(r.get(k) or "") for k in ("name", "company_name", "email", "contact_number", "user_id")).lower()]
        if q.get("status") and q["status"] != "all":
            rows = [r for r in rows if r["status"] == q["status"]]
        if q.get("license_type") and q["license_type"] != "all":
            rows = [r for r in rows if r["license_type"] == q["license_type"]]
        if q.get("usage") and q["usage"] != "all":
            if q["usage"] == "used":  # any recorded activity (the Overall Dashboard card's "Used")
                rows = [r for r in rows if r.get("used")]
            elif q["usage"] == "not_used":
                rows = [r for r in rows if r["kind"] == "customer" and not r.get("used")]
            else:
                rows = [r for r in rows if r["usage_category"] == q["usage"]]
        rows.sort(key=lambda r: r["registered_at"], reverse=True)
        try:
            page, size = max(int(q.get("page", 1)), 1), min(max(int(q.get("page_size", 25)), 1), 100)
        except ValueError:
            page, size = 1, 25
        return Response({"total": len(rows), "page": page, "page_size": size, "results": rows[(page - 1) * size: page * size],
                         "statuses": sorted({r["status"] for r in rows}), "project": {"code": p.code, "name": p.name, "tally_required": p.tally_serial_required, "manual": p.registration_method == "MANUAL"}})


def _manual_record(d):
    """Validated customer record for a manual add (Name, Contact, Email required; Company, GSTIN, Address optional)."""
    gstin = str(d.get("gstin") or "").strip().upper()
    if gstin and not re.fullmatch(r"\d{2}[A-Z]{5}\d{4}[A-Z][A-Z\d]Z[A-Z\d]", gstin):
        raise ValidationError({"gstin": ["Enter a valid 15-character GSTIN, or leave it blank."]})
    record = {"external_customer_id": f"MAN-{uuid.uuid4().hex[:12].upper()}", "customer_name": d.get("name"), "email": d.get("email"),
              "contact_number": d.get("contact_number"), "company_name": d.get("company_name"), "address": d.get("address"), "gstin": gstin}
    s._clean_customer(record)  # raises a field-level 422 before anything is written
    return record


def _password(d):
    pw = str(d.get("temporary_password") or "")
    if pw and not 8 <= len(pw) <= 128:
        raise ValidationError({"temporary_password": ["The temporary password must be 8-128 characters."]})
    return pw or None


def _manual_save(project, d, actor, app_url):
    record = _manual_record(d)
    reg, _ = universe.ingest(project, record, actor="manual")
    return universe.approve(reg.pk, d.get("license_type"), d.get("trial_days"), d.get("years"), actor=actor, app_url=app_url, password=_password(d))


class UniverseManualCustomerView(ProductView):
    """POST: add a customer by hand to a MANUAL (Non-Tally) project: validated, registered and approved in one step (no external API involved).
    The User ID / serial is allocated by the server; the temporary password is returned once and stored only as a hash."""

    def required(self, request, code):
        return [(code, "approve")]

    def post(self, request, code):
        p = self.project(code)
        if p.registration_method != "MANUAL":
            raise ValidationError({"project": ["This project is API integrated; customers are synchronised, not added by hand."]})
        with transaction.atomic():
            out = _manual_save(p, request.data, self.actor(), request.build_absolute_uri("/"))
        return Response(out, status=201)


class UniverseManualProjectView(AdminView):
    """POST: Non-Tally -> Add Project. Creates the MANUAL project and its first customer in ONE atomic save: if the customer is invalid, no project exists."""

    def post(self, request):
        d = request.data
        _manual_record(d)  # validate the customer first
        clean, errors = s.validate_project_data({"name": d.get("project_name"), "tally_serial_required": False, "developer_email": d.get("developer_email", "")})
        if errors:
            return Response({"message": "Please correct the highlighted fields.", "errors": {("project_name" if k == "name" else k): v for k, v in errors.items()}}, status=400)
        universe.term(IntegrationProject(trial_days=3, validity_years=1), d.get("license_type"), d.get("trial_days"), d.get("years"))  # licence term validated BEFORE anything is created
        project = None
        try:
            with transaction.atomic():
                project, _cred, _secret = s.create_project(clean, self.actor())
                out = _manual_save(project, d, self.actor(), request.build_absolute_uri("/"))
        except Exception:
            if project is not None and not IntegrationCustomer.objects.filter(project=project).exists():  # belt and braces if the DB did not roll back
                IntegrationProject.objects.filter(pk=project.pk).delete()
            raise
        out["project"] = {"code": project.code, "name": project.name}
        return Response(out, status=201)


# ------------------------------------------------------------------ customer popup
def _tally_block(project, reg, customer):
    if not project.tally_serial_required:
        return None
    if customer is not None and hasattr(customer, "tally_info"):
        t = customer.tally_info
        return {"tss_required": project.tss_verification_required, "verified": True, "serial": t.tally_serial, "edition": t.edition, "tss_active": t.tss_active, "tss_expiry": t.tss_expiry, "license_admin": t.license_admin,
                "virtual_user_limit": t.virtual_user_limit, "gateway_server": t.gateway_server, "gstin": t.gstin, "company_name": t.company_name, "verified_at": t.verified_at, "missing": []}
    payload = json.loads(reg.tally_payload or "{}") if reg else {}
    c = {"external_customer_id": reg.external_customer_id if reg else "", "customer_name": "", "email": reg.email if reg else "", "contact_number": ""}
    clean, problems = tally.validate_tally(payload, c, project.tss_verification_required)
    missing = [label for key, label in (("serial", "Tally Serial Number"), ("edition", "Tally Edition"), ("tss_active", "Tally Software Services (TSS)"), ("license_admin", "License Administrator"))
               if not payload.get(key) and (key != "tss_active" or project.tss_verification_required)]
    verified = not problems and not (reg and reg.tally_error)
    return {"tss_required": project.tss_verification_required, "verified": verified, "serial": payload.get("serial", ""), "edition": payload.get("edition", ""), "tss_active": payload.get("tss_active"), "tss_expiry": payload.get("tss_expiry"),
            "license_admin": payload.get("license_admin", ""), "virtual_user_limit": payload.get("virtual_user_limit"), "gateway_server": payload.get("gateway_server", ""), "gstin": str(payload.get("gstin") or "").upper(), "company_name": payload.get("company_name") or payload.get("company") or "",
            "verified_at": None, "missing": missing, "problems": problems + ([reg.tally_error] if reg and reg.tally_error and reg.tally_error not in problems else []),
            "title": tally.TITLE, "message": tally.MESSAGE}


def customer_detail(p, customer, user):
    now = timezone.now()
    lic = customer.license
    reg = getattr(customer, "registration", None)
    row = next((r for r in usage.customer_rows(p, now) if r["id"] == customer.pk), {})
    key = IntegrationActivationKey.objects.filter(license=lic, internal=True).exists()
    sessions = list(IntegrationSession.objects.filter(license=lic).order_by("-id")[:50])
    active = next((x for x in sessions if x.status == IntegrationSession.ACTIVE), None)
    events = IntegrationUsageEvent.objects.filter(license=lic)
    rep = usage_reports.usage_report(p, {"customer": str(customer.pk)})
    cust = rep["customers"][0] if rep["customers"] else {}
    today = now.astimezone(IST).date().isoformat()
    month = today[:7]
    daily = [d for d in rep["daily"] if d["customer_id"] == customer.pk]
    renewals = list(IntegrationRenewal.objects.filter(license=lic).order_by("-id")[:30])
    last_term = renewals[0] if renewals else None
    audit = IntegrationAudit.objects.filter(project=p, subject__in=[customer.user_id, customer.external_customer_id]).order_by("-id")[:60]
    transfers = events.filter(event_type="DEVICE_TRANSFER").order_by("-occurred_at")[:20]
    years = next((r.years for r in renewals if r.years), None)
    return {
        "kind": "customer", "id": customer.pk, "project": {"code": p.code, "name": p.name, "tally_required": p.tally_serial_required},
        "registration": {"name": customer.name, "company_name": customer.company_name, "email": customer.email, "contact_number": customer.contact_number, "address": customer.address, "gstin": customer.gstin,
                         "external_customer_id": customer.external_customer_id, "project": p.name, "registered_at": reg.created_at if reg else customer.created_at,
                         "source": reg.source if reg else "PUSH", "approval_status": "Approved", "approved_by": reg.decided_by if reg else "", "approved_at": reg.decided_at if reg else None},
        "tally": _tally_block(p, reg, customer),
        "account": {"user_id": customer.user_id, "delete_blocked": s.has_business_history(customer, ignore_paid=get_role(user) == Role.SUPERADMIN), "serial_number": customer.serial_number, "password_status": "Active",
                    "activation_key_status": "Generated (internal, hashed)" if key else "Pending", "account_status": "Active" if customer.active else "Suspended",
                    "locked": bool(customer.locked_until and customer.locked_until > now)},
        "license": {"license_type": lic.license_type, "type_label": TYPE_LABEL.get(lic.license_type), "trial_days": s.trial_days(lic), "years": years if lic.license_type == "ONE_YEAR" else None,
                    "starts_at": lic.starts_at, "expires_at": lic.expires_at, "paid": lic.paid, "remaining_days": _remaining(lic.expires_at, now), "state": s.license_state(lic, now),
                    "status": STATUS_LABEL.get(row.get("status"), row.get("status")), "renewal_required": s.license_state(lic, now) == "EXPIRED",
                    "last_renewal_at": next((r.created_at for r in renewals if r.action == "RENEWED"), None), "last_term_change_at": last_term.created_at if last_term else None},
        "usage": {"last_login": row.get("last_login"), "last_used": cust.get("last_used") or row.get("last_opened"), "total_logins": row.get("login_count", 0), "total_opens": row.get("opens", 0),
                  "active_days": row.get("active_days", 0), "category": row.get("usage_category") or ("not_used" if not row.get("used") else None),
                  "daily_minutes": next((d["active_minutes"] for d in daily if d["date"] == today), None) if cust.get("duration_available") else None,
                  "monthly_minutes": round(sum(d["active_minutes"] or 0 for d in daily if d["date"].startswith(month)), 1) if cust.get("duration_available") else None,
                  "duration_available": bool(cust.get("duration_available")), "note": "" if cust.get("duration_available") else "Duration is shown only when the project sends heartbeat events."},
        "devices": {"current": (active.device_name or active.device_id) if active else None, "active_session": bool(active), "last_seen_at": active.last_seen_at if active else None,
                    "last_transfer_at": transfers[0].occurred_at if transfers else None,
                    "history": [{"device": x.device_name or x.device_id, "status": x.status, "authorized_at": x.created_at, "ended_at": x.revoked_at, "reason": x.revoked_reason} for x in sessions]},
        "history": {"terms": [{"at": r.created_at, "action": r.action, "type": TYPE_LABEL.get(r.license_type), "years": r.years, "from": r.previous_expires_at, "to": r.new_expires_at, "by": r.actor} for r in renewals],
                    "audit": [{"at": a.created_at, "action": a.action, "detail": a.detail, "by": a.actor, "ok": a.ok} for a in audit]},
        "can": _caps(user, p.code),
    }


def _caps(user, code):
    f = lambda a: get_role(user) == Role.SUPERADMIN or user_can(user, code, a)  # noqa: E731
    return {"edit": f("edit"), "approve": f("approve"), "extend_trial": f("extend_trial"), "renew": f("renew"), "inactivate": f("inactivate"), "reset_password": f("edit"), "set_license": f("edit"), "delete": f("delete")}


def registration_detail(p, reg, user):
    now = timezone.now()
    row = universe.row(reg, now)
    return {
        "kind": "registration", "id": reg.pk, "project": {"code": p.code, "name": p.name, "tally_required": p.tally_serial_required},
        "registration": {"name": reg.name, "company_name": reg.company_name, "email": reg.email, "contact_number": reg.contact_number, "address": reg.address, "gstin": reg.gstin,
                         "external_customer_id": reg.external_customer_id, "project": p.name, "registered_at": reg.created_at, "source": reg.source,
                         "approval_status": REG_LABEL.get(reg.status, reg.status.title()), "approval_key": reg.status, "decided_by": reg.decided_by, "decided_at": reg.decided_at},
        "tally": _tally_block(p, reg, None),
        "account": {"user_id": row["user_id"], "user_id_rule": ("User ID = the verified Tally Serial Number" if p.tally_serial_required else "Unique 9-digit serial starting with 9 (User ID = Serial)"),
                    "suggested_user_id": universe.new_user_id() if reg.status != "APPROVED" else None,  # a suggestion only: uniqueness is re-checked at Save & Allow
                    "password_status": "Generated on approval unless set here (3-128 characters, any characters; must be changed at first login); sent once in the account email, stored only as a hash",
                    "activation_key_status": "Generated on approval (internal 9-character reference, hashed, never shown or emailed)"},
        "license_defaults": {"trial_days": p.trial_days, "years": p.validity_years},
        "preview": row["preview"],
        "can": _caps(user, p.code),
    }


def tallysl_customer(project, pk):
    """The GSTR2Tally customer `pk`, only inside the product mapped to this project."""
    from django.conf import settings
    from apps.tallysl.models import TallyCustomer
    code = (getattr(settings, "UNIVERSE_LEGACY_PROJECT_MAP", {}) or {}).get(project.code)
    c = TallyCustomer.objects.select_related("license", "tally_info").filter(product__code=code, pk=pk).first() if code else None
    if not c:
        raise NotFound("Unknown customer.")
    return c


_TALLYSL_TERMS = {"REGISTERED": "GRANTED", "LICENSE_ACTIVATED": "GRANTED", "TRIAL_EXTENDED": "EXTENDED", "LICENSE_CHANGED": "CHANGED",
                  "LICENSE_RENEWED": "RENEWED", "TRIAL_CANCELLED": "CANCELLED", "LICENSE_INACTIVATED": "SUSPENDED", "LICENSE_REACTIVATED": "REACTIVATED"}
_DMY = re.compile(r"(\d{2}/\d{2}/\d{4})")


def _tallysl_term(a):
    """One licence-history row from a GSTR2Tally audit entry (GSTR2Tally keeps no separate term table)."""
    detail = a.detail or ""
    dates = _DMY.findall(detail)
    new_part = detail.split("->", 1)[1] if a.action == "LICENSE_CHANGED" and "->" in detail else detail  # "Trial -> Lifetime (...)": the new type
    kind = next((label for label in ("Lifetime", "Licensed", "Trial") if label.lower() in new_part.lower()), "")
    if a.action in ("REGISTERED", "TRIAL_EXTENDED", "TRIAL_CANCELLED"):
        kind = "Trial"
    years = re.search(r"(\d+) year", new_part)
    lifetime = kind == "Lifetime" and a.action in ("LICENSE_ACTIVATED", "LICENSE_CHANGED")
    return {"at": a.created_at, "action": _TALLYSL_TERMS[a.action], "type": TALLYSL_TYPE.get(kind.upper(), kind) or "—",
            "years": int(years.group(1)) if years else None,
            "from": dates[0] if len(dates) >= 2 else "",
            "to": None if lifetime else (dates[-1] if dates and a.action != "LICENSE_CHANGED" else ""),  # None = "No expiry"
            "by": "auto-trial" if a.action == "REGISTERED" else a.actor}


def _tallysl_duration(lic):
    if lic.license_type == "LIFETIME":
        return "No expiry"
    if lic.license_type == "TRIAL":
        return f"{lic.trial_days} day(s)" if lic.trial_days else "—"
    if not (lic.activated_at and lic.expires_at):
        return "—"
    days = (lic.expires_at - lic.activated_at).days
    return f"{days // 365} year(s)" if days and days % 365 == 0 else f"{days} day(s)"


def tallysl_detail(project, pk, user):
    """Popup data for one GSTR2Tally row of the Customer List, in the same shape as the Universal customer popup
    (registration / tally / account / license / usage / devices / history). No secrets or hashes."""
    from apps.tallysl import services as tally_services
    from apps.tallysl.models import TallyCustomer
    c = tallysl_customer(project, pk)
    now = timezone.now()
    lic, info = getattr(c, "license", None), getattr(c, "tally_info", None)
    devices = list(c.devices.all())
    device = next((d for d in devices if d.revoked_at is None), None)
    state = tally_services.license_state(lic, now) if lic else "pending"
    caps = _caps(user, project.code)
    sup = get_role(user) == Role.SUPERADMIN
    usable = bool(lic and lic.status != "INACTIVE")
    try:
        availability = json.loads(info.availability or "{}") if info else {}
    except ValueError:
        availability = {}
    reported = sorted(k for k, v in availability.items() if v == "verified")
    rows = tally_services.usage_rows(TallyCustomer.objects.filter(pk=c.pk))
    use = rows[0][1] if rows else {}
    audit = list(c.audit.all()[:100])
    logins = [a for a in audit if a.action == "LOGIN"]
    session = c.sessions.filter(revoked_at__isnull=True, expires_at__gt=now, device=device).exists() if device else False
    transfer = c.transfer_events.order_by("-occurred_at").first()
    replaced = c.transfers.filter(kind="REPLACED").order_by("-id").first()
    last_transfer = max([x for x in ((transfer.occurred_at if transfer else None), (replaced.created_at if replaced else None)) if x], default=None)
    activated = next((a for a in reversed(audit) if a.action == "LICENSE_ACTIVATED"), None)
    status_label = {"active": "Active", "expired": "Expired", "cancelled": "Cancelled", "inactive": "Suspended", "pending": "Pending Activation"}.get(state, state)
    type_label = TALLYSL_TYPE.get(lic.license_type, lic.license_type) if lic else None
    return {
        "kind": "tallysl", "id": c.pk, "project": {"code": project.code, "name": project.name},
        # flat fields kept for older callers
        "name": c.name, "company_name": c.company_name, "email": c.email, "contact_number": c.contact_number, "gstin": c.gstin,
        "tally_serial": c.tally_serial, "registered_at": c.registered_at,
        "registration": {"name": c.name, "company_name": c.company_name, "email": c.email, "contact_number": c.contact_number, "address": "", "gstin": c.gstin,
                         "external_customer_id": "", "registered_at": c.registered_at, "source": "GSTR2Tally",
                         "approval_status": "Pending Activation" if state == "pending" else "Approved",
                         "approved_by": (activated.actor if activated else "auto-trial") if state != "pending" else "",
                         "approved_at": (activated.created_at if activated else c.registered_at) if state != "pending" else None},
        "tally": {"verified": bool(reported), "serial": c.tally_serial, "edition": info.edition if info else "",
                  "tss_details": info.tss_details if info else "", "license_admin": info.license_administrator if info else "",
                  "tss_expiry": info.tss_expiry_date if info else None, "virtual_user_limit": info.virtual_user_limit if info else None,
                  "gateway_server": info.gateway_server if info else "", "registered_email": info.registered_email if info else "",
                  "company_name": c.company_name, "gstin": c.gstin, "verified_at": info.reported_at if info and reported else None,
                  # kept for older callers
                  "tss_expiry_date": info.tss_expiry_date if info else None, "license_administrator": info.license_administrator if info else "",
                  "title": "Tally details not reported yet",
                  "message": "The GSTR2Tally application has not yet sent the Tally licence details read from TallyPrime. They appear here after the customer opens GSTR2Tally with TallyPrime running."},
        "account": {"user_id": c.tally_serial, "account_status": "Suspended" if not usable else "Active",
                    "locked": bool(c.locked_until and c.locked_until > now),
                    "password_status": "Changed by customer" if c.password_changed_at else "Temporary password issued",
                    "activation_key_status": f"Issued (ending {lic.activation_key_suffix})" if lic and lic.activation_key_suffix else "Automatic (device sign-in)",
                    "delete_blocked": False},
        "license": {"type": type_label, "type_label": type_label, "status": lic.status, "status_label": status_label, "state": state,
                    "activated_at": lic.activated_at, "starts_at": lic.activated_at, "paid": lic.paid, "trial_days": lic.trial_days, "years": None,
                    "expires_at": None if lic.license_type == "LIFETIME" else lic.expires_at,
                    "remaining_days": None if lic.license_type == "LIFETIME" else _remaining(lic.expires_at, now),
                    "renewal_required": state == "expired", "duration_label": _tallysl_duration(lic),
                    "last_renewal_at": next((a.created_at for a in audit if a.action == "LICENSE_RENEWED"), None)} if lic else None,
        "usage": {"last_login": logins[0].created_at if logins else None, "last_used": use.get("last_opened"), "total_logins": len(logins),
                  "total_opens": use.get("opens", 0), "active_days": use.get("active_days", 0),
                  "category": use.get("category") if use.get("category") in ("speed", "normal", "new", "one_time") else "not_used",
                  "duration_available": False, "daily_minutes": None, "monthly_minutes": None,
                  "note": "Duration is not reported by GSTR2Tally; opens and sign-ins are counted."},
        "device": {"name": device.device_name, "app_version": device.app_version, "last_seen_at": device.last_seen_at} if device else None,
        "devices": {"current": (device.device_name or str(device.device_id)) if device else None, "app_version": device.app_version if device else "",
                    "active_session": session, "last_seen_at": device.last_seen_at if device else None, "last_transfer_at": last_transfer,
                    "history": [{"device": d.device_name or str(d.device_id), "status": "ACTIVE" if d.revoked_at is None else "REVOKED",
                                 "authorized_at": d.enrolled_at, "ended_at": d.revoked_at, "reason": d.revoked_reason} for d in devices]},
        "history": {"terms": [_tallysl_term(a) for a in audit if a.action in _TALLYSL_TERMS],
                    "audit": [{"at": a.created_at, "action": a.action, "detail": a.detail, "by": a.actor, "ok": "FAILED" not in a.action} for a in audit]},
        "can": {"edit": caps["edit"], "delete": caps["delete"],
                "activate": bool(usable and caps["edit"]), "set_license": bool(usable and caps["edit"]),
                "reset_password": bool(usable and sup),
                "resend": bool(usable and caps["edit"]),
                "extend_trial": bool(usable and caps["extend_trial"] and lic.license_type == "TRIAL"),
                "cancel": bool(caps["inactivate"] and lic and lic.license_type == "TRIAL" and lic.status == "ACTIVE"),
                "renew": bool(usable and caps["renew"] and lic.license_type == "LICENSED"),
                "inactivate": bool(lic and caps["inactivate"])},
    }


class TallyslEdit(serializers.Serializer):  # same fields and limits as the GSTR2Tally customer edit
    name = serializers.CharField(max_length=100, required=False)
    email = serializers.EmailField(required=False)
    contact_number = serializers.CharField(max_length=20, required=False)
    company_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    gstin = serializers.RegexField(r"^$|^[0-9]{2}[A-Za-z0-9]{13}$", required=False, allow_blank=True)
    password = serializers.CharField(max_length=128, required=False, allow_blank=True, trim_whitespace=False)

    def validate_password(self, value):
        if value and len(value) < 3:
            raise serializers.ValidationError("At least 3 characters.")
        return value


class UniverseCustomerView(ProductView):
    """GET popup data / PATCH edit. `kind` is registration (not yet approved) or customer (approved)."""

    def required(self, request, code):
        return [(code, {"GET": "view", "DELETE": "delete"}.get(request.method, "edit"))]

    def _target(self, code, kind, pk):
        p = self.project(code)
        if kind == "registration":
            reg = Reg.objects.select_related("project", "customer").filter(project=p, pk=pk).first()  # scoped by the URL project: no cross-project access
            if not reg:
                raise NotFound("Unknown registration.")
            return p, reg, None
        if kind == "customer":
            c = IntegrationCustomer.objects.select_related("license", "project").filter(project=p, pk=pk, deleted_at__isnull=True).first()
            if not c:
                raise NotFound("Unknown customer.")
            return p, None, c
        raise NotFound("Unknown record type.")

    def get(self, request, code, kind, pk):
        if kind == "tallysl":
            return Response({"record": tallysl_detail(self.project(code), pk, request.user)})
        p, reg, c = self._target(code, kind, pk)
        q = request.query_params
        data = customer_detail(p, c, request.user) if c else registration_detail(p, reg, request.user)
        if reg and q.get("license_type"):
            t = universe.term(p, q["license_type"], q.get("trial_days"), q.get("years"))
            data["preview"] = {"license_type": t["license_type"], "starts_at": t["starts_at"], "expires_at": t["expires_at"]}
        return Response({"record": data})

    def patch(self, request, code, kind, pk):
        if kind == "tallysl":
            from apps.tallysl import services as tally_services
            p = self.project(code)
            data = TallyslEdit(data=request.data)
            data.is_valid(raise_exception=True)
            if data.validated_data.get("password") and get_role(request.user) != Role.SUPERADMIN:  # same rule as Reset Password
                raise PermissionDenied("Only a Super Admin can set a customer's password.")
            tally_services.update_customer(tallysl_customer(p, pk), data.validated_data, request.user, tally_services.client_ip(request))
            return Response({"record": tallysl_detail(p, pk, request.user)})
        p, reg, c = self._target(code, kind, pk)
        body = request.data
        who = self.actor()
        if reg:
            if reg.status in (Reg.APPROVED,):
                raise IntegrationError("INVALID_STATE", "Edit the approved customer instead.", 409)
            clean = s._clean_customer({"external_customer_id": reg.external_customer_id, **{k: body[k] for k in ("customer_name", "email", "contact_number") if k in body}}, require_all=False)
            if "email" in clean and (IntegrationCustomer.objects.filter(project=p, email=clean["email"]).exists() or Reg.objects.filter(project=p, email=clean["email"]).exclude(pk=reg.pk).exists()):
                raise IntegrationError("DUPLICATE_EMAIL", "Another customer of this project already uses this email address.", 409)
            for src, dst in (("customer_name", "name"), ("email", "email"), ("contact_number", "contact_number")):
                if src in clean:
                    setattr(reg, dst, clean[src])
            for f, n in (("company_name", 150), ("address", 300), ("gstin", 15)):
                if f in body:
                    setattr(reg, f, str(body[f] or "").strip()[:n])
            reg.save()
            s.audit(p, "registration.edited", reg.external_customer_id, actor=who)
            return Response({"record": registration_detail(p, reg, request.user)})
        if "email" in body and Reg.objects.filter(project=p, email=str(body["email"]).strip().lower()).exclude(customer=c).exists():
            raise IntegrationError("DUPLICATE_EMAIL", "Another customer of this project already uses this email address.", 409)
        if body.get("password"):
            if not (get_role(request.user) == Role.SUPERADMIN or user_can(request.user, code, "edit")):
                raise PermissionDenied("Not allowed to set passwords.")
            universe.admin_set_password(c, body["password"], who)
        s.edit_customer(c, body, actor=who)
        for f, n in (("company_name", 150), ("address", 300), ("gstin", 15)):
            if f in body:
                setattr(c, f, str(body[f] or "").strip()[:n])
        c.save()
        s.audit(p, "customer.edited", c.user_id, actor=who)
        c.refresh_from_db()
        return Response({"record": customer_detail(p, c, request.user)})


def _delete_customer(self, request, code, kind, pk):
    """Project-scoped safe delete (soft): revokes sessions/devices/keys, locks access, keeps audit + history, hides the customer everywhere (no legacy fallback)."""
    p = self.project(code)
    if kind == "tallysl":  # same permanent delete (and audit entry) as the GSTR2Tally customer screen
        from apps.tallysl import services as tally_services
        tally_services.delete_customer(tallysl_customer(p, pk), request.user, tally_services.client_ip(request))
        return Response(status=204)
    if kind == "registration":  # pending / held / rejected registration: no customer, licence or history exists, so it is simply removed
        reg = Reg.objects.filter(project=p, pk=pk).first()
        if not reg:
            raise NotFound("Unknown registration.")
        if reg.status == Reg.APPROVED or reg.customer_id:
            raise s.IntegrationError("REGISTRATION_APPROVED", "This registration was approved; delete the customer instead.", 409)
        with transaction.atomic():
            from .models import IntegrationTallyPending
            IntegrationTallyPending.objects.filter(project=p, external_customer_id=reg.external_customer_id).delete()
            s.audit(p, "registration.deleted", reg.external_customer_id, actor=self.actor(), detail=f"status={reg.status}; serial/email/external id freed")
            reg.delete()
        return Response(status=204)
    if kind != "customer":
        raise ValidationError({"kind": ["Only a registration or an approved customer can be deleted."]})
    c = IntegrationCustomer.objects.select_related("license", "project").filter(project=p, pk=pk, deleted_at__isnull=True).first()  # scoped by the URL project
    if not c:
        raise NotFound("Unknown customer.")
    sup = get_role(request.user) == Role.SUPERADMIN  # a Superadmin may delete a customer whose only history is a paid licence term
    if s.has_business_history(c, ignore_paid=sup):  # protected report / transaction / usage history: Inactivate / Reactivate only
        raise s.IntegrationError("HISTORY_PROTECTED", "This customer has report, transaction or usage history and cannot be deleted. Use Inactivate instead (Reactivate restores access).", 409)
    with transaction.atomic():  # eligible: revoke access, release serial / User ID / external id / email; licence history stays on the tombstone + audit
        s.delete_customer(c, actor=self.actor())
        s.permanent_delete_customer(c, actor=self.actor(), ignore_paid=sup)
    return Response(status=204)


UniverseCustomerView.delete = _delete_customer


def tallysl_action(project, pk, action, request):
    """Account / License actions of the GSTR2Tally popup. They run the GSTR2Tally services, so rules and audit entries are the same."""
    from apps.tallysl import emails, services as tally_services
    from apps.tallysl.models import TallyLicense
    c, user, body, ip = tallysl_customer(project, pk), request.user, request.data, tally_services.client_ip(request)
    lic = getattr(c, "license", None)
    if lic is None or (lic.status == TallyLicense.INACTIVE and action != "reactivate"):
        raise IntegrationError("INVALID_STATE", "This customer has no usable licence.", 409)
    result = {}
    try:
        if action == "cancel":
            tally_services.cancel_trial(c, user, ip)
        elif action == "inactivate":
            tally_services.inactivate_license(c, user, ip)
        elif action == "reactivate":
            tally_services.reactivate_license(c, user, ip)
        elif action == "renew":
            tally_services.renew_license(c, user, ip)
        elif action == "resend-setup":
            c, raw = tally_services.issue_temp_password(c, user, ip, "resend")
            sent = emails.send_welcome(c, raw) == "accepted"
            result = {"email_sent": sent, **({} if sent else {"temporary_password": raw})}  # shown once only if the email failed
        elif action == "activate":
            plan = str(body.get("license_plan") or "").upper()
            if plan != "TRIAL" and body.get("paid") is not True and not lic.paid:
                raise IntegrationError("PAYMENT_REQUIRED", "Confirm payment (Paid) before activating a paid license.", 422)
            tally_services.activate_license(c, plan, body.get("trial_days"), user, ip, years=body.get("years"), custom_days=body.get("custom_days"), keep_key=True)
            if body.get("paid") is True and not lic.paid:
                TallyLicense.objects.filter(customer=c).update(paid=True, paid_at=timezone.now())
                tally_services.audit("PAYMENT_CONFIRMED", "Paid confirmed at license activation", customer=c, actor=tally_services.actor_name(user), ip=ip)
        elif action == "extend-trial":
            tally_services.extend_trial(c, body.get("days"), user, ip)
        elif action == "reset-password":
            if get_role(user) != Role.SUPERADMIN:
                raise PermissionDenied("Only a Super Admin can reset a customer's password.")
            c, raw = tally_services.issue_temp_password(c, user, ip, "reset-password")
            result = {"temporary_password": raw, "email_sent": emails.send_welcome(c, raw) == "accepted"}  # shown once, never stored
        else:
            raise NotFound("Unknown action.")
    except tally_services.TallyError as exc:
        raise IntegrationError(str(exc.code).upper(), str(exc), exc.status)
    return {"record": tallysl_detail(project, pk, user), "result": result}


class UniverseCustomerActionView(UniverseCustomerView):
    NEEDS = {"approve": "approve", "hold": "approve", "reject": "approve", "retry-tally": "approve", "extend-trial": "extend_trial", "renew": "renew", "set-license": "edit",
             "inactivate": "inactivate", "reactivate": "inactivate", "cancel": "inactivate", "expire": "edit", "restore": "delete", "permanent-delete": "delete", "restore-license": "inactivate", "reset-password": "edit", "resend-setup": "edit", "activate": "edit"}
    REG_ACTIONS = ("approve", "hold", "reject", "retry-tally")

    def required(self, request, code):
        need = self.NEEDS.get(self.kwargs.get("action"))
        return [(code, need)] if need else None

    def post(self, request, code, kind, pk, action):
        if kind == "tallysl":
            return Response(tallysl_action(self.project(code), pk, action, request))
        if action == "activate":  # only GSTR2Tally rows; Universal customers use set-license
            raise NotFound("Unknown action.")
        if action == "permanent-delete":
            if get_role(request.user) != Role.SUPERADMIN:
                raise PermissionDenied("Only a Superadmin can permanently delete a customer.")
            p = self.project(code)
            c = IntegrationCustomer.objects.select_related("license", "project").filter(project=p, pk=pk, deleted_at__isnull=False).first()
            if not c:
                raise NotFound("Unknown deleted customer.")
            if request.data.get("confirm") != c.user_id:
                raise ValidationError({"confirm": ["Type the customer's User ID to confirm permanent deletion."]})
            s.permanent_delete_customer(c, actor=self.actor(), ignore_paid=True)
            return Response({"result": {"permanently_deleted": True}})
        if action == "restore":
            p = self.project(code)
            c = IntegrationCustomer.objects.select_related("license", "project").filter(project=p, pk=pk, deleted_at__isnull=False).first()  # project-scoped
            if not c:
                raise NotFound("Unknown deleted customer.")
            pw = s.restore_customer(c, actor=self.actor())
            mail_status = universe.send_setup_email(c, request.headers.get("Origin", ""), self.actor(), temporary_password=pw)
            c = IntegrationCustomer.objects.select_related("license", "project").get(pk=c.pk)
            return Response({"record": customer_detail(p, c, request.user), "result": {"restored": True, "setup_email": mail_status, "license_review_required": True}})
        p, reg, c = self._target(code, kind, pk)
        who, body = self.actor(), request.data
        if (action in self.REG_ACTIONS) != (kind == "registration"):
            raise ValidationError({"action": [f"'{action}' does not apply to a {kind}."]})
        if kind == "registration":
            out = None
            if action == "approve":
                out = universe.approve(reg.pk, body.get("license_type"), body.get("trial_days"), body.get("years"), actor=who, app_url=request.headers.get("Origin", ""),
                                       password=body.get("password") if "password" in body else None, user_id=body.get("user_id") or None, custom_days=body.get("custom_days"))
                c = IntegrationCustomer.objects.select_related("license", "project").get(pk=out["customer_id"])
                return Response({"result": out, "record": customer_detail(p, c, request.user)})
            if action == "hold":
                universe.hold(reg.pk, who, str(body.get("note") or ""))
            elif action == "reject":
                universe.reject(reg.pk, who, str(body.get("note") or ""))
            else:
                universe.retry_tally(reg, pull.fetch_tally, who)
            reg.refresh_from_db()
            return Response({"record": registration_detail(p, reg, request.user)})
        lic, result = c.license, None
        if action == "extend-trial":
            s.extend_trial(lic, body.get("days"), who, body.get("reason") or "")
        elif action == "renew":
            s.renew_license(lic, who)
        elif action == "set-license":
            if lic.license_type == "LIFETIME" and s.license_state(lic) == "ACTIVE" and body.get("license_type") != "LIFETIME" and not body.get("confirm"):
                raise IntegrationError("CONFIRMATION_REQUIRED", "Changing an active Lifetime license to a time-limited one restricts access. Confirm to continue.", 409)
            if body.get("activation_form") is True and body.get("license_type") != "TRIAL" and body.get("paid") is not True and not lic.paid:
                raise IntegrationError("PAYMENT_REQUIRED", "Confirm payment (Paid) before activating a paid license.", 422)
            s.set_license_type(lic, body.get("license_type"), body.get("trial_days"), who, years=body.get("years"), custom_days=body.get("custom_days"), allow_custom=True)
            if body.get("paid") is True and not lic.paid:
                from django.utils import timezone as _tz
                lic.paid, lic.paid_at = True, _tz.now()
                lic.save(update_fields=["paid", "paid_at"])
                s.audit(c.project, "license.paid_confirmed", c.user_id, actor=who)
        elif action == "restore-license":
            s.restore_license(lic, who)
        elif action == "cancel":
            s.cancel_license(lic, who)
        elif action == "expire":
            s.expire_license(lic, who)
        elif action == "inactivate":
            s.set_customer_active(c, False, who)
        elif action == "reactivate":
            s.set_customer_active(c, True, who)
        elif action == "reset-password":
            result = universe.reset_password(c, who)
        elif action == "resend-setup":
            result = {"setup_email": universe.send_setup_email(c, request.headers.get("Origin", ""), who)}
        else:
            raise NotFound("Unknown action.")
        c = IntegrationCustomer.objects.select_related("license", "project").get(pk=c.pk)
        return Response({"record": customer_detail(p, c, request.user), "result": result})


# ------------------------------------------------------------------ Project Hub (server-side search / filter / pagination)
class UniverseHubView(UniverseProjectsView):
    """Projects list for UNIVERSE -> Projects. Filtered by the caller's authorisation FIRST, then search / type / status, then paginated in the database."""

    def get(self, request):
        from django.db.models import Count, Q
        q = request.query_params
        qs = IntegrationProject.objects.filter(license_policy="CALENDAR")
        if get_role(request.user) != Role.SUPERADMIN:
            qs = qs.filter(pk__in=[p.pk for p in universe_projects(request.user)])
        term = (q.get("search") or "").strip()
        if term:
            qs = qs.filter(Q(name__icontains=term) | Q(code__icontains=term))
        if q.get("type") == "tally":
            qs = qs.exclude(registration_method="MANUAL")  # every API-integrated project (Tally Required Yes or No) is a Tally SL project
        elif q.get("type") == "non-tally":
            qs = qs.filter(registration_method="MANUAL")  # only manual-customer projects are Non-Tally SL
        summary_qs = qs  # counts for the summary cards: this category, ignoring the status filter and paging
        status = q.get("status")
        if status == "archived":
            qs = qs.filter(status=IntegrationProject.ARCHIVED) if hasattr(IntegrationProject, "ARCHIVED") else qs.filter(status="ARCHIVED")
        elif status == "active":
            qs = qs.filter(status=IntegrationProject.ACTIVE, enabled=True)
        elif status == "pending":
            qs = qs.filter(status=IntegrationProject.SETUP_PENDING, enabled=True)
        elif status == "suspended":
            qs = qs.filter(Q(enabled=False) | Q(status=IntegrationProject.DISABLED))
        try:
            page, size = max(int(q.get("page", 1)), 1), min(max(int(q.get("page_size", 20)), 1), 100)
        except ValueError:
            page, size = 1, 20
        total = qs.count()
        rows = (qs.annotate(n_customers=Count("customers", filter=Q(customers__deleted_at__isnull=True), distinct=True),
                            n_open=Count("registrations", filter=Q(registrations__status__in=[Reg.PENDING_REVIEW, Reg.PENDING_TALLY, Reg.HELD]), distinct=True))
                .select_related("sync_checkpoint").order_by("name", "code")[(page - 1) * size: page * size])
        is_super = get_role(request.user) == Role.SUPERADMIN
        out = []
        for p in rows:
            cp = getattr(p, "sync_checkpoint", None)
            real = tallysl_rows(p, timezone.now())  # count the same GSTR2Tally / legacy rows the Customer List shows
            serials = {r["user_id"] for r in real}
            external = len(real) + sum(r["user_id"] not in serials for r in legacy_rows(p, timezone.now()))
            out.append({"code": p.code, "name": p.name, "type": "Non-Tally" if p.registration_method == "MANUAL" else "Tally", "tally_required": p.tally_serial_required, "manual": p.registration_method == "MANUAL",
                        "status": "Archived" if p.status == "ARCHIVED" else "Suspended" if (not p.enabled or p.status == IntegrationProject.DISABLED) else "Active" if p.status == IntegrationProject.ACTIVE else "Pending",
                        "api_status": {"integration": p.status, "sync": cp.status if cp else "NEVER", "last_error": cp.last_error if cp else ""},
                        "customer_count": p.n_customers + p.n_open + external, "last_sync_at": cp.last_success_at if cp else None,
                        "can": {"dashboard": _can(request.user, p.code, ":dashboard", "view"), "customers": _can(request.user, p.code, "", "view"), **project_actions(request.user, p)}})
        legacy = legacy_project_rows(request.user) if q.get("type") == "tally" and page == 1 else []
        summary = {"total": summary_qs.count(),
                   "active": summary_qs.filter(status=IntegrationProject.ACTIVE, enabled=True).count(),
                   "pending": summary_qs.filter(status=IntegrationProject.SETUP_PENDING).count(),
                   "archived": summary_qs.filter(status="ARCHIVED").count()}
        return Response({"total": total, "page": page, "page_size": size, "results": out, "legacy": legacy, "can_add": is_super, "summary": summary})


class UniverseProjectDetailView(UniverseProjectsView):
    """One project for the workspace header: 404 when it does not exist (or is not UNIVERSE), 403 when this staff member may not see it."""

    def get(self, request, code):
        p = IntegrationProject.objects.filter(code=code.upper(), license_policy="CALENDAR").first()
        if not p:
            raise NotFound("Project not found.")
        if p.pk not in [x.pk for x in universe_projects(request.user)]:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("You do not have access to this project.")
        return Response({"project": {"code": p.code, "name": p.name, "tally_required": p.tally_serial_required, "status": p.status, "enabled": p.enabled},
                         "can": {"dashboard": _can(request.user, p.code, ":dashboard", "view"), "customers": _can(request.user, p.code, "", "view"),
                                 **project_actions(request.user, p)}})
