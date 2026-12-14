"""Business rules of the Universal Licensing API. Views stay thin; everything transactional lives here."""
import hashlib
import hmac
import json
import re
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, identify_hasher, make_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from apps.registrations import mailer

from .models import (
    IntegrationActivationKey, IntegrationApiConfig, IntegrationAudit, IntegrationCredential, IntegrationCustomer, IntegrationIdempotency,
    IntegrationLicense, IntegrationProject, IntegrationRenewal, IntegrationSession, IntegrationSyncLog, IntegrationTallyInfo, IntegrationUsageEvent,
)

USAGE_EVENTS = ("APP_OPEN", "LOGIN", "HEARTBEAT", "LOGOUT", "DEVICE_ACTIVATION", "DEVICE_TRANSFER", "IDLE_START", "IDLE_END")
ACTIVITY_EVENTS = ("APP_OPEN", "LOGIN", "HEARTBEAT", "DEVICE_ACTIVATION")  # events that count as "the customer used the app"
SYNC_EVENTS = ("CUSTOMER_UPDATED", "EMAIL_CHANGED", "CONTACT_UPDATED", "CUSTOMER_INACTIVATED", "CUSTOMER_REACTIVATED", "LICENSE_STATUS_UPDATED")
MAX_LOGIN_FAILURES, LOCK_MINUTES = 5, 15
MAX_KEY_ATTEMPTS = 5
PASSWORD_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789"


class IntegrationError(Exception):
    """Carries the stable machine-readable error code returned to the calling project."""

    def __init__(self, code, message, status=400, data=None):
        super().__init__(message)
        self.code, self.message, self.status, self.data = code, message, status, data or {}


# ------------------------------------------------------------------ small helpers
def _sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _hmac(value):
    return hmac.new(settings.SECRET_KEY.encode(), value.encode(), hashlib.sha256).hexdigest()


def mask_email(address):
    user, _, domain = (address or "").partition("@")
    return f"{user[:2]}***@{domain}" if domain else "***"


def audit(project, action, subject="", ok=True, detail="", actor="", ip=""):
    try:
        IntegrationAudit.objects.create(project=project, action=action[:60], subject=str(subject)[:120], ok=ok, detail=str(detail)[:300], actor=actor[:80], ip=(ip or "")[:45])
    except Exception:  # an audit failure must never change the API outcome
        pass


def mark_step(project, step):
    """Records that the project's backend really called `step`; the integration turns ACTIVE only when all required steps were seen."""
    steps = project.steps
    if step in steps:
        return
    steps.append(step)
    project.verified_steps = json.dumps(steps)
    if project.status == IntegrationProject.SETUP_PENDING and all(s in steps for s in IntegrationProject.REQUIRED_STEPS):
        project.status = IntegrationProject.ACTIVE
    project.save(update_fields=["verified_steps", "status", "updated_at"])


# ------------------------------------------------------------------ credentials / projects
def issue_credential(project):
    """Retires any current credential of the project and returns (credential, secret). The secret is shown exactly once."""
    secret = "nxs_" + secrets.token_urlsafe(32)
    with transaction.atomic():
        IntegrationCredential.objects.filter(project=project, active=True).update(active=False, revoked_at=timezone.now())
        cred = IntegrationCredential.objects.create(
            project=project, client_id="nxc_" + secrets.token_hex(8), secret_hash=_sha(secret), secret_hint=secret[-4:])
    return cred, secret


# ------------------------------------------------------------------ developer credential handoff (one-time link + out-of-band code)
HANDOFF_SALT, HANDOFF_HOURS = "nexus.int.dev-credential-handoff", 24


def public_frontend_url(origin=""):
    """Public Nexus SPA base WITHOUT a trailing slash, e.g. https://saiinfosysmdu.in/nexus. Source: NEXUS_PUBLIC_FRONTEND_URL, else the request Origin.
    The deployment base path (NEXUS_FRONTEND_BASE_PATH, default /nexus) is added only if the address has no path - never removed, never doubled.
    Never touches the Universal API base. Returns "" when no usable http(s) address exists."""
    from urllib.parse import urlsplit, urlunsplit
    raw = str(getattr(settings, "NEXUS_PUBLIC_FRONTEND_URL", "") or getattr(settings, "NEXUS_PUBLIC_APP_URL", "") or origin or "").strip()
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return ""
    path = "/" + "/".join(x for x in parts.path.split("/") if x)  # collapses // and trailing /
    base = "/" + str(getattr(settings, "NEXUS_FRONTEND_BASE_PATH", "/nexus") or "").strip("/")
    if path == "/" and base != "/":
        path = base
    return urlunsplit((parts.scheme, parts.netloc, "" if path == "/" else path, "", ""))


def developer_credentials_link(token, origin=""):
    """https://host/nexus/developer-credentials?token=<token> (token is URL-safe signing output; quoted anyway)."""
    base = public_frontend_url(origin)
    return f"{base}/developer-credentials?token={token}" if base else ""  # token left exactly as signed (URL-safe chars plus ':')


def issue_handoff(project):
    """ONE short-lived, single-use, signed link bound to the project's CURRENT credential (and the tail of its secret hash, so it dies after use or
    after any rotation). No separate code. Nothing is stored; no secret is recovered or created here."""
    from django.core import signing
    cred = IntegrationCredential.objects.filter(project=project, active=True).first()
    if cred is None:
        raise IntegrationError("NO_CREDENTIALS", "This project has no active Client ID. Issue credentials first.", 409)
    token = signing.dumps({"c": cred.pk, "p": project.code, "h": cred.secret_hash[-16:]}, salt=HANDOFF_SALT)
    return cred, token


def redeem_handoff(token, ip=""):
    """The developer opens the link and confirms: Nexus generates a NEW secret for the SAME Client ID, shows it once, and the previous secret
    stops working. Expired, used, rotated, tampered or wrong-project links are refused."""
    from django.core import signing
    try:
        data = signing.loads(str(token or ""), salt=HANDOFF_SALT, max_age=HANDOFF_HOURS * 3600)
    except signing.SignatureExpired:
        raise IntegrationError("HANDOFF_EXPIRED", "This credential link has expired. Ask the Nexus administrator to send a new one.", 400)
    except signing.BadSignature:
        raise IntegrationError("HANDOFF_INVALID", "This credential link is invalid.", 400)
    with transaction.atomic():
        cred = IntegrationCredential.objects.select_for_update().select_related("project").filter(pk=data.get("c"), active=True).first()
        if cred is None or cred.project.code != data.get("p") or cred.secret_hash[-16:] != data.get("h"):
            raise IntegrationError("HANDOFF_USED", "This credential link was already used or the credentials were rotated. Ask for a new link.", 400)
        secret = "nxs_" + secrets.token_urlsafe(32)
        cred.secret_hash, cred.secret_hint = _sha(secret), secret[-4:]
        cred.save(update_fields=["secret_hash", "secret_hint"])
        audit(cred.project, "credentials.handoff_redeemed", cred.client_id, ip=ip)  # never the secret or the token
    from .credential_push import push_rotated
    sync = push_rotated(cred.project, cred.client_id, secret)  # project backends with a configured receiver get it automatically
    return {"project_code": cred.project.code, "project_name": cred.project.name, "client_id": cred.client_id, "api_secret": secret, "sync": sync,
            "note": "Shown once. " + ("Your backend has already received it automatically." if sync["pushed"] else
                                      "Store it in your backend's secret store.") + " The previous secret no longer works."}


def authenticate_client(client_id, secret):
    cred = IntegrationCredential.objects.select_related("project").filter(client_id=client_id or "", active=True).first()
    if not cred or not secret or not hmac.compare_digest(cred.secret_hash, _sha(secret)):
        return None
    return cred


PROJECT_FIELDS = (
    "name", "frontend_url", "backend_url", "auth_method", "framework", "health_path", "registration_method", "tally_serial_required", "tss_verification_required", "allow_shared_email", "usage_protects_delete",
    "serial_prefix", "serial_length", "activation_key_length", "device_limit", "default_license_type", "trial_days",
    "transfer_policy", "auto_sync", "usage_tracking", "welcome_email_mode", "activation_email_mode", "validity_years",
)


def truthy(v):
    return v.strip().lower() in ("true", "1", "yes", "on") if isinstance(v, str) else bool(v)


def validate_project_data(data, creating=True):
    errors, clean = {}, {}
    code = str(data.get("code", "")).strip().upper()
    auto = creating and not code  # the Add Project form never sends a code: the server allocates PREFIX001 atomically
    if auto:
        name = normalize_project_name(data.get("name", ""))
        if not name:
            errors["name"] = ["Project Name is required."]
        elif not re.fullmatch(r"[A-Z0-9][A-Z0-9 &.\-_/()]{1,119}", name):
            errors["name"] = ["Use 2-120 letters, digits, spaces and & . - _ / ( )."]
        elif IntegrationProject.objects.filter(name__iexact=name).exists():
            errors["name"] = ["A project with this name already exists."]
        clean["name"] = name
        email = str(data.get("developer_email", "")).strip()
        tally_on = str(data.get("tally_serial_required", "")).strip().lower() in ("true", "1", "yes", "on")
        tally_sl = str(data.get("category", "")).lower() == "tally"  # created from Tally SL Projects: API integration whether Tally Required is Yes or No
        if tally_on or tally_sl or email:  # Developer Email optional only for manual Non-Tally projects
            try:
                validate_email(email)
            except DjangoValidationError:
                errors["developer_email"] = ["Developer Email is invalid."]
        if tally_sl and not tally_on:
            clean["registration_method"] = "API_TALLY"  # Tally SL category, Tally verification not required; stays API-integrated, Setup Pending
        elif not tally_on:  # new Non-Tally projects: customers are managed manually in Nexus, no API integration required
            clean["registration_method"], clean["status"] = "MANUAL", IntegrationProject.ACTIVE
        clean["_developer_email"] = email
        clean["_auto_code"] = True
        cp = str(data.get("customer_path", "")).strip()
        if cp and not cp.startswith("/"):
            errors["customer_path"] = ["The endpoint must start with /"]
        clean["_customer_path"] = cp or "/customers"
    elif creating:
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{1,39}", code):
            errors["code"] = ["Project code must be 2-40 characters: capital letters, digits and underscore, starting with a letter."]
        elif IntegrationProject.objects.filter(code=code).exists():
            errors["code"] = ["A project with this code already exists."]
        clean["code"] = code
    for f in ("name", "frontend_url", "backend_url"):
        if f == "name" and auto:
            continue
        if f == "frontend_url" and not creating and "frontend_url" in data:  # optional for backend-only integrations
            clean[f] = str(data.get(f, "")).strip()
            continue
        if f in ("frontend_url", "backend_url") and auto:
            clean[f] = str(data.get(f, "")).strip()  # may stay empty until the API workspace (project is saved as Setup Pending)
            continue
        if f in data or creating:
            v = str(data.get(f, "")).strip()
            if not v:
                errors[f] = ["This field is required."]
            clean[f] = v
    for f in ("frontend_url", "backend_url"):
        if clean.get(f) and not re.match(r"^https?://[^\s/]+", clean[f]):
            errors[f] = ["Enter a valid backend API URL beginning with https://"]
    for f in PROJECT_FIELDS:
        if f in data and f not in clean:
            clean[f] = data[f]
    for f in ("tally_serial_required", "tss_verification_required", "allow_shared_email", "usage_protects_delete", "auto_sync", "usage_tracking"):
        if f in clean:  # a form posts "true"/"false" strings: never treat the text "false" as True
            clean[f] = clean[f].strip().lower() in ("true", "1", "yes", "on") if isinstance(clean[f], str) else bool(clean[f])
    for f, lo, hi in (("serial_length", 6, 18), ("activation_key_length", 6, 12), ("device_limit", 1, 20), ("trial_days", 1, 365), ("validity_years", 1, 10)):
        if f in clean:
            try:
                clean[f] = int(clean[f])
                if not lo <= clean[f] <= hi:
                    raise ValueError
            except (TypeError, ValueError):
                errors[f] = [f"Enter a number between {lo} and {hi}."]
    if "serial_prefix" in clean and not re.fullmatch(r"\d{1,3}", str(clean["serial_prefix"])):
        errors["serial_prefix"] = ["The serial prefix must be 1-3 digits."]
    if "serial_prefix" in clean and "serial_length" in clean and "serial_prefix" not in errors and "serial_length" not in errors:
        if len(str(clean["serial_prefix"])) >= clean["serial_length"]:
            errors["serial_prefix"] = ["The prefix must be shorter than the serial length."]
    if clean.get("default_license_type", "TRIAL") not in ("TRIAL", "ONE_YEAR", "LIFETIME"):
        errors["default_license_type"] = ["Choose Trial, 1 Year or Lifetime."]
    if clean.get("transfer_policy", "SELF") not in ("SELF", "DISABLED"):
        errors["transfer_policy"] = ["Choose Self transfer or Disabled."]
    rules = data.get("usage_rules")
    if rules is not None:
        try:
            nd, sd = int(rules["new_days"]), int(rules["speed_min_days"])
            if nd < 1 or not 1 <= sd <= 30:
                raise ValueError
            clean["usage_rules"] = json.dumps({"new_days": nd, "speed_min_days": sd})
        except (KeyError, TypeError, ValueError):
            errors["usage_rules"] = ["Provide new_days (>=1) and speed_min_days (1-30)."]
    return clean, errors


def normalize_project_name(raw):
    return re.sub(r"\s+", " ", str(raw or "")).strip().upper()


def code_prefix(name):
    """First meaningful alphabetic token of the name, at most 6 letters (GSTR2TALLY -> GSTR, MOTHYS INVENTORY -> MOTHYS, PMP RICE MILL -> PMP)."""
    for token in re.split(r"[^A-Za-z]+", str(name or "")):
        if token:
            return token.upper()[:6]
    return "PRJ"


def next_project_code(name):
    """The next free PREFIX### (preview; the authoritative value is allocated inside create_project). Continues past 999 as PREFIX1000."""
    prefix = code_prefix(name)
    used = [int(m.group(1)) for c in IntegrationProject.objects.filter(code__istartswith=prefix).values_list("code", flat=True)
            if (m := re.fullmatch(rf"{prefix}(\d{{3,}})", c.upper()))]
    return f"{prefix}{(max(used) + 1 if used else 1):03d}"


def project_config_defaults(developer_email, customer_path="/customers"):
    return {
        "customer_path": customer_path,
        "developer_email": developer_email,
        "field_mapping": json.dumps({"external_customer_id": "id", "customer_name": "name", "email": "email", "contact_number": "phone"}),
        "pagination": json.dumps({"type": "page", "page_param": "page", "size_param": "page_size", "page_size": 100, "results_path": "results"}),
    }


def create_project(clean, actor=""):
    if clean.pop("_auto_code", False):
        dev_email = clean.pop("_developer_email", "")
        cust_path = clean.pop("_customer_path", "/customers")
        for _ in range(8):  # unique constraint + retry = collision-free under concurrent creation
            clean["code"] = next_project_code(clean["name"])
            try:
                with transaction.atomic():
                    project, cred, secret = _create_project(clean, actor)
                    IntegrationApiConfig.objects.get_or_create(project=project, defaults=project_config_defaults(dev_email, cust_path))
                return project, cred, secret
            except IntegrityError:
                continue
        raise IntegrationError("CODE_ALLOCATION_FAILED", "Generated Project Code already exists; retry allocation.", 409)
    return _create_project(clean, actor)


def _create_project(clean, actor=""):
    clean.setdefault("license_policy", "CALENDAR")  # new Universal projects use exact calendar years; existing ones keep their rule
    clean.setdefault("trial_days", 3)
    with transaction.atomic():
        project = IntegrationProject.objects.create(**clean)
        cred, secret = issue_credential(project)
        audit(project, "project.created", project.code, actor=actor)
    return project, cred, secret


# ------------------------------------------------------------------ serial / passwords
def generate_serial(project):
    prefix, length = str(project.serial_prefix), project.serial_length
    for _ in range(50):
        serial = prefix + "".join(str(secrets.randbelow(10)) for _ in range(length - len(prefix)))
        if not IntegrationCustomer.objects.filter(serial_number=serial).exists():
            return serial
    raise IntegrationError("SERIAL_EXHAUSTED", "Could not allocate a free serial number.", 503)


def generate_password(length=10):
    return "".join(secrets.choice(PASSWORD_ALPHABET) for _ in range(length))


def generate_activation_key(length):
    return "".join(str(secrets.randbelow(10)) for _ in range(length))


# ------------------------------------------------------------------ licence state
def license_state(lic, now=None):
    now = now or timezone.now()
    if not lic.customer.active:
        return "INACTIVE"
    if lic.status == IntegrationLicense.PENDING:
        return "PENDING_APPROVAL"
    if lic.status == IntegrationLicense.SUSPENDED:
        return "SUSPENDED"
    if lic.status == IntegrationLicense.CANCELLED:
        return "CANCELLED"
    if lic.expires_at and lic.expires_at <= now:
        return "EXPIRED"
    return "ACTIVE"


def license_payload(lic):
    return {
        "license_id": lic.pk, "customer_id": lic.customer_id, "license_type": lic.license_type, "state": license_state(lic),
        "starts_at": lic.starts_at, "expires_at": lic.expires_at, "serial_number": lic.customer.serial_number, "user_id": lic.customer.user_id,
        "paid": lic.paid,
    }


def add_calendar_years(moment, years):
    """Exact calendar-year arithmetic. Leap-day rule: a licence starting on 29 February that ends in a non-leap year ends on 28 February."""
    try:
        return moment.replace(year=moment.year + years)
    except ValueError:  # 29 Feb -> non-leap year
        return moment.replace(year=moment.year + years, day=28)


def record_term(lic, action, previous, actor="", years=None):
    IntegrationRenewal.objects.create(license=lic, action=action, license_type=lic.license_type, years=years, previous_expires_at=previous,
                                      new_expires_at=lic.expires_at, actor=actor[:80])


def _years_expiry(lic, base, years=None):
    project = lic.customer.project
    if project.license_policy == "CALENDAR":
        return add_calendar_years(base, years or project.validity_years)
    return base + timedelta(days=365 * (years or 1))  # LEGACY projects (Mothys): 365-day years; one year unless the admin picked more


def consumed_trial(project, serial):
    """(started_at, expires_at) of a trial this serial already consumed in the project, else None."""
    from .models import IntegrationTrialLedger
    row = IntegrationTrialLedger.objects.filter(project=project, serial=str(serial or "")).first()
    return (row.started_at, row.expires_at) if row else None


def grant(lic, license_type, now=None, days=None, years=None, actor=""):
    now = now or timezone.now()
    previous = lic.expires_at
    lic.license_type, lic.status, lic.starts_at = license_type, IntegrationLicense.ACTIVE, now
    if license_type == IntegrationLicense.LIFETIME:
        lic.expires_at = None
    elif license_type == IntegrationLicense.TRIAL:
        lic.expires_at = now + timedelta(days=days or lic.customer.project.trial_days)
        prior = None if lic.pk else consumed_trial(lic.customer.project, lic.customer.serial_number)
        if prior:  # same serial registered before: the original trial window applies, never a fresh one
            lic.starts_at, lic.expires_at = prior
    elif license_type == "CUSTOM":  # new Universal projects only: an approved number of days from the start date
        lic.expires_at = now + timedelta(days=int(days))
    else:
        lic.expires_at = _years_expiry(lic, now, years)
    lic.save()
    record_term(lic, "GRANTED", previous, actor, years)


# ------------------------------------------------------------------ validation
def _clean_customer(data, require_all=True):
    errors, out = {}, {}
    for field, label in (("external_customer_id", "External customer id"), ("customer_name", "Customer name"), ("email", "Email"), ("contact_number", "Contact number")):
        if field not in data and not require_all:
            continue
        value = str(data.get(field) or "").strip()
        if not value:
            errors[field] = [f"{label} is required."]
        out[field] = value
    if out.get("email") and "email" not in errors:
        try:
            validate_email(out["email"])
            out["email"] = out["email"].lower()
        except DjangoValidationError:
            errors["email"] = ["Enter a valid email address."]
    if out.get("contact_number") and "contact_number" not in errors:
        digits = re.sub(r"\D", "", out["contact_number"])
        if not re.fullmatch(r"[+\d][\d\s\-()]*", out["contact_number"]) or not 7 <= len(digits) <= 15:
            errors["contact_number"] = ["Enter a valid contact number (7-15 digits)."]
    if out.get("customer_name") and not 2 <= len(out["customer_name"]) <= 150:
        errors["customer_name"] = ["Customer name must be 2-150 characters."]
    if out.get("external_customer_id") and len(out["external_customer_id"]) > 100:
        errors["external_customer_id"] = ["External customer id is too long."]
    if errors:
        raise IntegrationError("VALIDATION_ERROR", "Please correct the request fields.", 422, {"fields": errors})
    return out


# ------------------------------------------------------------------ welcome email
SHORT_NAMES = {"MOTHYS": "Mothys Inventory"}  # name used in customer e-mails
PLAN_LABEL = {"TRIAL": "Trial", "ONE_YEAR": "1 Year", "LIFETIME": "Lifetime", "CUSTOM": "Custom"}


def trial_days(lic):
    """Length of a Trial in days (start -> expiry, so an extension is included); None for other types."""
    if lic.license_type != IntegrationLicense.TRIAL or not lic.starts_at or not lic.expires_at:
        return None
    return max(round((lic.expires_at - lic.starts_at).total_seconds() / 86400), 1)


def _validity_text(lic):
    if lic.status == IntegrationLicense.PENDING:
        return "Pending approval – application access starts once Sai Infosys approves your licence"
    if lic.license_type == IntegrationLicense.LIFETIME:
        return "No expiry"
    when = timezone.localtime(lic.expires_at).strftime("%d/%m/%Y") if lic.expires_at else "—"
    days = trial_days(lic)
    return f"{days} days (expires {when})" if days else f"Expires {when}"


def send_welcome(customer, password):
    """Sends the credentials once. The password is only ever held in memory here and is never stored or logged."""
    project, lic = customer.project, customer.license
    name = SHORT_NAMES.get(project.code, project.name)
    plan, validity = PLAN_LABEL.get(lic.license_type, lic.license_type), _validity_text(lic)
    label = "Trial Days / Expiry Date" if lic.license_type == IntegrationLicense.TRIAL else "Expiry Date"
    rows = [("Serial Number", customer.serial_number), ("User ID", customer.user_id), ("Temporary Password", password), ("License Type", plan), (label, validity), ("Login", project.frontend_url)]
    text = (f"Dear {customer.name},\n\nYour {name} account has been created successfully.\n\n"
            f"Serial Number: {customer.serial_number}\n\nUser ID: {customer.user_id}\n\nTemporary Password: {password}\n\n"
            f"License Type: {plan}\n\n{label}: {validity}\n\nLogin:\n{project.frontend_url}\n\nRegards,\nSai Infosys")
    subject = f"{name} – Your Login Details"
    status = mailer.deliver(subject, text, customer.email, html=mailer.render_html(subject, f"Your {name} account has been created successfully.", rows),
                            kind="int_welcome", project=project.code, event_id=f"int-welcome-{customer.pk}-{secrets.token_hex(3)}")
    customer.welcome_email_status = status
    customer.save(update_fields=["welcome_email_status", "updated_at"])
    return status


def resend_welcome(customer, actor=""):
    """Used when the first welcome email failed or was lost: issues a NEW temporary password (the old one is not recoverable)."""
    password = generate_password()
    customer.password_hash = make_password(password)
    customer.must_change_password, customer.failed_logins, customer.locked_until = False, 0, None
    customer.save(update_fields=["password_hash", "must_change_password", "failed_logins", "locked_until", "updated_at"])
    status = send_welcome(customer, password)
    audit(customer.project, "customer.welcome_resent", customer.user_id, ok=status != "failed", actor=actor, detail=status)
    return status


# ------------------------------------------------------------------ idempotency
def idem_lookup(project, endpoint, key, payload):
    if not key:
        return None
    rec = IntegrationIdempotency.objects.filter(project=project, endpoint=endpoint, key=key).first()
    if not rec:
        return None
    if rec.request_hash != _sha(json.dumps(payload, sort_keys=True, default=str)):
        raise IntegrationError("IDEMPOTENCY_KEY_REUSED", "This Idempotency-Key was already used with a different request.", 422)
    return rec.status_code, json.loads(rec.response)


# ------------------------------------------------------------------ registration
def register_customer(project, data, idem_key="", send_email=True, actor="", serial_override=None, tally_info=None):
    """Creates customer + licence + credentials atomically, then emails the credentials. Returns (http_status, body)."""
    c = _clean_customer(data)
    payload = {k: c[k] for k in sorted(c)}
    replay = idem_lookup(project, "register", idem_key, payload)
    if replay:
        return replay[0], {**replay[1], "idempotent_replay": True}
    reconcile_orphan_registrations(project, c["external_customer_id"])
    purge_stale_deleted(project, c["external_customer_id"], str(serial_override or (tally_info or {}).get("tally_serial") or ""), c["email"])
    if IntegrationCustomer.objects.filter(project=project, external_customer_id=c["external_customer_id"]).exists():
        existing = IntegrationCustomer.objects.select_related("license").get(project=project, external_customer_id=c["external_customer_id"])
        if existing.deleted_at:
            raise IntegrationError("CUSTOMER_DELETED", "This external customer id belongs to a deleted customer; restore it from Nexus Universal.", 409, {"customer_id": existing.pk})
        raise IntegrationError("CUSTOMER_ALREADY_REGISTERED", "This external customer id is already registered.", 409,
                               {"customer_id": existing.pk, "license_id": existing.license.pk, "serial_number": existing.serial_number})
    if not project.allow_shared_email and IntegrationCustomer.objects.filter(project=project, email=c["email"], deleted_at__isnull=True).exists():
        raise IntegrationError("DUPLICATE_EMAIL", "Another customer of this project already uses this email address.", 409)
    if serial_override and IntegrationCustomer.objects.filter(serial_number=serial_override).exists():
        raise IntegrationError("DUPLICATE_TALLY_SERIAL", "This Tally Serial Number is already registered in Nexus.", 409)
    password = generate_password()
    for attempt in range(5):
        try:
            with transaction.atomic():
                customer = IntegrationCustomer.objects.create(
                    project=project, external_customer_id=c["external_customer_id"], name=c["customer_name"], email=c["email"],
                    contact_number=c["contact_number"], serial_number=(serial := serial_override or generate_serial(project)), user_id=serial,
                    password_hash=make_password(password), must_change_password=False)  # the issued password stays until the customer changes it
                lic = IntegrationLicense(customer=customer, license_type=project.default_license_type, status=IntegrationLicense.PENDING)
                if project.default_license_type == IntegrationLicense.TRIAL:  # a trial needs no payment: usable at once
                    now = timezone.now()
                    lic.status, lic.starts_at, lic.expires_at = IntegrationLicense.ACTIVE, now, now + timedelta(days=project.trial_days)
                    prior = consumed_trial(project, serial)
                    if prior:  # previously consumed trial entitlement is never reset
                        lic.starts_at, lic.expires_at = prior
                lic.save()  # paid types stay PENDING_APPROVAL until a Super Admin / verified entitlement approves them
                if tally_info:
                    IntegrationTallyInfo.objects.create(customer=customer, **tally_info)
                    if (tally_info.get("gstin") and not customer.gstin) or (tally_info.get("company_name") and not customer.company_name):
                        customer.gstin, customer.company_name = customer.gstin or tally_info.get("gstin", ""), customer.company_name or tally_info.get("company_name", "")
                        customer.save(update_fields=["gstin", "company_name"])
                body = {
                    "status": "REGISTERED", "customer_id": customer.pk, "license_id": lic.pk, "serial_number": serial, "user_id": serial,
                    "license_type": lic.license_type, "license_state": license_state(lic), "expires_at": lic.expires_at,
                    "welcome_email": "queued" if send_email else "skipped",
                }
                if idem_key:
                    IntegrationIdempotency.objects.create(project=project, endpoint="register", key=idem_key,
                                                          request_hash=_sha(json.dumps(payload, sort_keys=True, default=str)),
                                                          status_code=201, response=json.dumps(body, default=str))
            break
        except IntegrityError:
            replay = idem_lookup(project, "register", idem_key, payload)
            if replay:
                return replay[0], {**replay[1], "idempotent_replay": True}
            if IntegrationCustomer.objects.filter(project=project, external_customer_id=c["external_customer_id"]).exists():
                raise IntegrationError("CUSTOMER_ALREADY_REGISTERED", "This external customer id is already registered.", 409)
            if not project.allow_shared_email and IntegrationCustomer.objects.filter(project=project, email=c["email"]).exists():
                raise IntegrationError("DUPLICATE_EMAIL", "Another customer of this project already uses this email address.", 409)
            if attempt == 4:
                raise IntegrationError("SERIAL_EXHAUSTED", "Could not allocate a free serial number.", 503)
    audit(project, "customer.registered", customer.user_id, actor=actor, detail=f"external={customer.external_customer_id}")
    if send_email:
        body["welcome_email"] = send_welcome(customer, password)
    del password
    return 201, body


def bulk_import(project, items, send_email=True, actor=""):
    results = []
    for i, item in enumerate(items):
        try:
            _, body = register_customer(project, item, idem_key="", send_email=send_email, actor=actor)
            results.append({"index": i, "external_customer_id": item.get("external_customer_id"), "ok": True, "serial_number": body["serial_number"]})
        except IntegrationError as exc:
            log_sync(project, "BULK_IMPORT", item.get("external_customer_id", ""), "FAILED", exc, {k: item.get(k) for k in ("external_customer_id", "customer_name", "email", "contact_number")})
            results.append({"index": i, "external_customer_id": item.get("external_customer_id"), "ok": False, "error": {"code": exc.code, "message": exc.message}})
    return results


# ------------------------------------------------------------------ sync
def log_sync(project, event, external_id, status, exc=None, payload=None):
    IntegrationSyncLog.objects.create(
        project=project, event=event[:30], external_customer_id=str(external_id or "")[:100], status=status,
        error_code=getattr(exc, "code", "")[:40] if exc else "", error=(getattr(exc, "message", str(exc)) if exc else "")[:300],
        payload=json.dumps(payload or {}, default=str))
    project.last_sync_status, project.last_sync_at = status, timezone.now()
    project.save(update_fields=["last_sync_status", "last_sync_at", "updated_at"])


def sync_customer(project, data, retry_of=None):
    external_id = str(data.get("external_customer_id") or "").strip()
    event = str(data.get("event") or "CUSTOMER_UPDATED").upper()
    sync_fields = {k: data[k] for k in ("customer_name", "email", "contact_number", "active", "license_status", "has_transaction_history") if k in data}
    try:
        if event not in SYNC_EVENTS:
            raise IntegrationError("VALIDATION_ERROR", f"event must be one of {', '.join(SYNC_EVENTS)}.", 422)
        customer = lookup_customer(project, external_id)
        if not customer:
            raise IntegrationError("CUSTOMER_NOT_FOUND", "No customer is registered for this external customer id.", 404)
        with transaction.atomic():
            lic = IntegrationLicense.objects.select_for_update().get(pk=customer.license.pk)
            changed = []
            partial = {k: v for k, v in sync_fields.items() if k in ("customer_name", "email", "contact_number")}
            if partial:
                clean = _clean_customer({"external_customer_id": external_id, **partial}, require_all=False)
                if "customer_name" in clean:
                    customer.name = clean["customer_name"]
                if "email" in clean:
                    if not project.allow_shared_email and IntegrationCustomer.objects.filter(project=project, email=clean["email"]).exclude(pk=customer.pk).exists():
                        raise IntegrationError("DUPLICATE_EMAIL", "Another customer of this project already uses this email address.", 409)
                    customer.email = clean["email"]
                if "contact_number" in clean:
                    customer.contact_number = clean["contact_number"]
                changed += list(partial)
            if "has_transaction_history" in sync_fields:
                customer.has_business_history = bool(sync_fields["has_transaction_history"]) or customer.has_business_history  # never cleared by the project
                changed.append("has_transaction_history")
            if event == "CUSTOMER_INACTIVATED" or sync_fields.get("active") is False:
                customer.active = False
                changed.append("active")
                _revoke_all(lic, "customer_inactivated")
            elif event == "CUSTOMER_REACTIVATED" or sync_fields.get("active") is True:
                customer.active = True
                changed.append("active")
            if "license_status" in sync_fields:
                wanted = str(sync_fields["license_status"]).upper()
                if wanted == "SUSPENDED":
                    lic.status = IntegrationLicense.SUSPENDED
                    _revoke_all(lic, "license_suspended")
                elif wanted == "ACTIVE" and lic.status == IntegrationLicense.SUSPENDED:
                    lic.status = IntegrationLicense.ACTIVE
                else:  # a project can never grant or approve a licence through sync
                    raise IntegrationError("LICENSE_STATUS_NOT_ALLOWED", "Sync can only suspend a licence or lift a suspension.", 422)
                lic.save(update_fields=["status"])
                changed.append("license_status")
            customer.save()
        log_sync(project, event, external_id, "OK", payload=sync_fields)
        audit(project, f"sync.{event.lower()}", external_id, detail=",".join(changed))
        return {"status": "SYNCED", "customer_id": customer.pk, "changed": changed, "license_state": license_state(lic)}
    except IntegrationError as exc:
        if retry_of is None:
            log_sync(project, event, external_id, "FAILED", exc, {**sync_fields, "event": event})
        raise


def retry_sync(log):
    payload = json.loads(log.payload or "{}")
    payload.setdefault("event", log.event)
    if log.event == "BULK_IMPORT":
        _, _body = register_customer(log.project, payload, send_email=True)
        result = {"status": "SYNCED"}
    else:
        result = sync_customer(log.project, {"external_customer_id": log.external_customer_id, **payload}, retry_of=log.pk)
    log.status, log.retries, log.error, log.error_code = "RETRIED", log.retries + 1, "", ""
    log.save()
    return result


# ------------------------------------------------------------------ authentication
def _find_customer(project, user_id):
    customer = IntegrationCustomer.objects.select_related("license", "project").filter(project=project, user_id=str(user_id or "").strip(), deleted_at__isnull=True).first()
    return customer


def lookup_customer(project, external_id="", user_id="", serial=""):
    """Project-scoped, non-deleted lookup. external id first, then tolerant fallbacks: `GSTR-{serial}` <-> serial_number/user_id (migrated customers)."""
    qs = IntegrationCustomer.objects.select_related("license", "project").filter(project=project, deleted_at__isnull=True)
    ext, uid, ser = str(external_id or "").strip(), str(user_id or "").strip(), str(serial or "").strip()
    if ext:
        c = qs.filter(external_customer_id=ext).first() or qs.filter(external_customer_id__iexact=ext).first()
        if c:
            return c
        tail = ext.split("-", 1)[1] if "-" in ext else ext
        c = qs.filter(Q(serial_number=tail) | Q(user_id=tail) | Q(external_customer_id=f"GSTR-{tail}")).first()
        if c:
            return c
    if uid:
        c = qs.filter(user_id=uid).first()
        if c:
            return c
    if ser:
        return qs.filter(Q(serial_number=ser) | Q(external_customer_id=f"GSTR-{ser}")).first()
    return None


def _verify(project, user_id, matches, ip=""):
    """Lock-out aware identity check. Identical error for an unknown user and a wrong secret."""
    customer = _find_customer(project, user_id)
    now = timezone.now()
    if customer and customer.locked_until and customer.locked_until > now:
        audit(project, "auth.locked", user_id, ok=False, ip=ip)
        raise IntegrationError("ACCOUNT_LOCKED", "Too many failed attempts. Try again later.", 423, {"retry_after_seconds": int((customer.locked_until - now).total_seconds())})
    if not customer or not matches(customer):
        if customer:
            customer.failed_logins += 1
            if customer.failed_logins >= MAX_LOGIN_FAILURES:
                customer.locked_until, customer.failed_logins = now + timedelta(minutes=LOCK_MINUTES), 0
            customer.save(update_fields=["failed_logins", "locked_until"])
        audit(project, "auth.failed", user_id, ok=False, ip=ip)
        raise IntegrationError("INVALID_CREDENTIALS", "The User ID or password is incorrect.", 401)
    if customer.failed_logins or customer.locked_until:
        customer.failed_logins, customer.locked_until = 0, None
        customer.save(update_fields=["failed_logins", "locked_until"])
    return customer


def verify_credentials(project, user_id, password, ip=""):
    """Checks User ID + password with lock-out."""
    return _verify(project, user_id, lambda c: bool(password) and check_password(str(password), c.password_hash), ip)


def verify_identity(project, data, ip=""):
    """Activate User: the customer proves who they are with the password OR with the e-mail address registered for the account
    (the key is then sent only to that address). A wrong e-mail counts as a failed attempt, exactly like a wrong password."""
    if data.get("password"):
        return verify_credentials(project, data.get("user_id"), data.get("password"), ip)
    email = str(data.get("email") or "").strip().lower()
    return _verify(project, data.get("user_id"), lambda c: bool(email) and c.email.lower() == email, ip)


def auth_verify(project, data, ip=""):
    customer = verify_credentials(project, data.get("user_id"), data.get("password"), ip)
    audit(project, "auth.verified", customer.user_id, ip=ip)
    state = license_state(customer.license)
    if state != "ACTIVE" and project.license_policy == "CALENDAR":
        # New Universal projects: an unambiguous denial (HTTP 403, no session, no device authorisation) - never a 200 that looks like a success.
        audit(project, "auth.license_denied", customer.user_id, ok=False, ip=ip, detail=state)
        raise IntegrationError(f"LICENSE_{state}", {"EXPIRED": "License Expired - renewal required.", "PENDING_APPROVAL": "The licence is awaiting approval."}.get(state, f"The licence is {state.lower().replace('_', ' ')}."), 403,
                               {"license_state": state, "authorized": False, "license": license_payload(customer.license)})
    device_id = str(data.get("device_id") or "").strip()
    mine = customer.license.sessions.filter(status="ACTIVE", device_id=device_id).first() if device_id else None
    return {
        # additive for every project: credentials are proven (`verified`) but protected use is allowed ONLY when `authorized` is true
        "authorized": state == "ACTIVE", "denial_reason": None if state == "ACTIVE" else state,
        # logging in again on the device that already holds the licence: no activation key and no transfer are needed
        "device_authorized": bool(mine), "session_id": mine.pk if mine else None,
        "verified": True, "customer_id": customer.pk, "external_customer_id": customer.external_customer_id, "user_id": customer.user_id,
        "name": customer.name, "email": customer.email, "must_change_password": customer.must_change_password,
        "license": license_payload(customer.license), "active_devices": customer.license.sessions.filter(status="ACTIVE").count(),
    }


def change_password(project, data, ip=""):
    """THE password change for every Universal project. Updates only this account's central hash and ends its sessions."""
    uid, current, new = str(data.get("user_id") or "").strip(), data.get("current_password"), data.get("new_password")
    fields = {} if uid else {"user_id": ["Required."]}
    if not isinstance(current, str) or not current:
        fields["current_password"] = ["Required."]
    if not isinstance(new, str) or len(new) < 8:
        fields["new_password"] = ["At least 8 characters."]
    if fields:
        message = "The new password must be at least 8 characters." if list(fields) == ["new_password"] else "Please correct the highlighted fields."
        raise IntegrationError("VALIDATION_ERROR", message, 422, {"fields": fields})
    _limit_password_change(project, uid, ip)
    customer = _find_customer(project, uid)  # scoped to the authenticated project; deleted accounts are not found
    if not customer:
        audit(project, "auth.password_change_failed", uid, ok=False, ip=ip, detail="USER_NOT_FOUND")
        raise IntegrationError("USER_NOT_FOUND", "No account with this User ID exists in this project.", 404)
    if not customer.active:
        audit(project, "auth.password_change_failed", uid, ok=False, ip=ip, detail="ACCOUNT_INACTIVE")
        raise IntegrationError("ACCOUNT_INACTIVE", "This account is inactive.", 403)
    try:
        identify_hasher(customer.password_hash)
        usable = getattr(customer, "license", None) is not None
    except ValueError:
        usable = False
    if not usable:
        audit(project, "auth.password_change_failed", uid, ok=False, ip=ip, detail="INVALID_NEXUS_ACCOUNT")
        raise IntegrationError("INVALID_NEXUS_ACCOUNT", "This account is not set up for password sign-in. Contact the administrator.", 400)
    wrong = IntegrationError("INVALID_CURRENT_PASSWORD", "The current password is incorrect.", 400)
    try:  # outside the transaction below: a failed attempt must stay counted towards the lock-out
        customer = verify_credentials(project, uid, current, ip)
    except IntegrationError as exc:
        if exc.code == "INVALID_CREDENTIALS":
            raise wrong
        raise
    if new == current:
        raise IntegrationError("VALIDATION_ERROR", "Choose a password different from the current one.", 422, {"fields": {"new_password": ["Must differ from the current password."]}})
    new_hash = make_password(new)
    with transaction.atomic():
        locked = IntegrationCustomer.objects.select_for_update().get(pk=customer.pk)
        if locked.password_hash != customer.password_hash:  # changed by someone else since it was verified
            raise wrong
        locked.password_hash, locked.must_change_password = new_hash, False
        locked.save(update_fields=["password_hash", "must_change_password", "updated_at"])
        revoked = _revoke_all(customer.license, "password_changed")
        customer.license.activation_keys.filter(internal=False, used_at__isnull=True).update(transfer_hash="", pending_device_id="")  # pending device transfers
    _void_reset_code(customer)
    audit(project, "auth.password_changed", customer.user_id, ip=ip, detail=f"sessions_revoked={revoked}")
    return {"changed": True, "sessions_revoked": revoked, "login_required": True}


PASSWORD_CHANGE_WINDOW_MINUTES = 15


def _limit_password_change(project, uid, ip=""):
    """At most N attempts per account per window, counted in the database so every worker shares the count."""
    limit = int(getattr(settings, "INTEGRATION_PASSWORD_CHANGE_ATTEMPTS", 10))
    window = PASSWORD_CHANGE_WINDOW_MINUTES * 60
    mine = IntegrationIdempotency.objects.filter(project=project, endpoint="cpw.attempt", key__startswith=_sha(uid.lower())[:32])
    mine.filter(created_at__lt=timezone.now() - timedelta(seconds=window)).delete()
    if mine.count() >= limit:
        audit(project, "auth.password_change_failed", uid, ok=False, ip=ip, detail="RATE_LIMIT_EXCEEDED")
        raise IntegrationError("RATE_LIMIT_EXCEEDED", "Too many password change attempts. Try again later.", 429, {"retry_after_seconds": window})
    IntegrationIdempotency.objects.create(project=project, endpoint="cpw.attempt", key=f"{_sha(uid.lower())[:32]}:{secrets.token_hex(8)}",
                                          request_hash="", status_code=0, response="")


def _void_reset_code(customer):
    """An emailed reset code issued before the change stops working; the hourly send limit is kept."""
    from django.core.cache import cache
    key = f"int:pwreset:{customer.pk}"
    entry = cache.get(key)
    if entry:
        cache.set(key, {**entry, "n": RESET_MAX_ATTEMPTS}, RESET_MINUTES * 60)


RESET_MINUTES = 10
RESET_CODE_LENGTH = 6      # documented OTP contract: 6 digits, valid 10 minutes, single use, 5 attempts, 3 sends/hour
RESET_MAX_ATTEMPTS = 5
RESET_MAX_SENDS_PER_HOUR = 3


def _reset_target(project, data):
    """Account for a reset request: by User ID / Tally Serial, or by registered email when it matches exactly one account.
    An email shared by several accounts needs the User ID (returns None, never revealing which accounts exist)."""
    uid, email = str(data.get("user_id") or data.get("serial_number") or "").strip(), str(data.get("email") or "").strip().lower()
    qs = IntegrationCustomer.objects.select_related("license", "project").filter(project=project, deleted_at__isnull=True, active=True)
    if uid:
        c = qs.filter(Q(user_id=uid) | Q(serial_number=uid)).first()
        return c if c and (not email or c.email.lower() == email) else None
    if email:
        found = list(qs.filter(email__iexact=email)[:2])
        return found[0] if len(found) == 1 else None
    return None


def forgot_password(project, data, ip=""):
    """Emails a one-time reset code. Same response for unknown / ambiguous accounts (no account enumeration)."""
    from django.core.cache import cache
    from apps.registrations import mailer
    customer = _reset_target(project, data)
    if customer:
        now = timezone.now().timestamp()
        key = f"int:pwreset:{customer.pk}"
        prev = cache.get(key) or {}
        sends = [t for t in prev.get("sends", []) if now - t < 3600]
        if len(sends) >= RESET_MAX_SENDS_PER_HOUR:
            raise IntegrationError("RATE_LIMITED", "Too many reset codes were requested. Try again later.", 429)
        code = generate_activation_key(RESET_CODE_LENGTH)
        cache.set(key, {"h": hashlib.sha256(code.encode()).hexdigest(), "n": 0, "sends": sends + [now]}, RESET_MINUTES * 60)
        subject = f"{project.name} password reset code"
        mailer.deliver(subject, f"Dear {customer.name},\n\nYour {project.name} password reset code is {code}. It is valid for {RESET_MINUTES} minutes and can be used once.\n\nIf you did not ask for this, ignore this email.\n\nRegards,\nSai Infosys",
                       customer.email, html=mailer.render_html(subject, "Password reset", [("User ID", customer.user_id), ("Reset code", code), ("Valid for", f"{RESET_MINUTES} minutes")]),
                       kind="int_pwreset", project=project.code, event_id=f"int-pwreset-{customer.pk}-{secrets.token_hex(3)}")
        audit(project, "auth.forgot_password", customer.user_id, ip=ip)
    return {"sent": True, "expires_in_seconds": RESET_MINUTES * 60, "code_length": RESET_CODE_LENGTH}


def reset_password_with_code(project, data, ip=""):
    from django.core.cache import cache
    customer = _reset_target(project, data)
    new, code = str(data.get("new_password") or ""), str(data.get("reset_code") or "").strip()
    if len(new) < 8:
        raise IntegrationError("VALIDATION_ERROR", "The new password must be at least 8 characters.", 422, {"fields": {"new_password": ["At least 8 characters."]}})
    key = f"int:pwreset:{customer.pk}" if customer else ""
    entry = cache.get(key) if key else None
    if not entry or entry["n"] >= RESET_MAX_ATTEMPTS or not hmac.compare_digest(entry["h"], hashlib.sha256(code.encode()).hexdigest()):
        if entry:
            entry["n"] += 1
            cache.set(key, entry, RESET_MINUTES * 60)
        audit(project, "auth.reset_failed", str(data.get("user_id") or ""), ok=False, ip=ip)
        raise IntegrationError("RESET_CODE_INVALID", "The reset code is invalid or expired.", 400)
    cache.delete(key)
    customer.password_hash, customer.must_change_password = make_password(new), False
    customer.failed_logins, customer.locked_until = 0, None
    customer.save(update_fields=["password_hash", "must_change_password", "failed_logins", "locked_until", "updated_at"])
    _revoke_all(customer.license, "password_reset")
    audit(project, "auth.password_reset", customer.user_id, ip=ip)
    return {"reset": True}


def validate_license(project, data):
    customer = lookup_customer(project, data.get("external_customer_id"), data.get("user_id"), data.get("serial_number"))
    if not customer:
        raise IntegrationError("CUSTOMER_NOT_FOUND", "No customer matches the supplied identifier.", 404)
    lic = customer.license
    payload = license_payload(lic)
    payload["valid"] = payload["state"] == "ACTIVE"
    payload["active_devices"] = lic.sessions.filter(status="ACTIVE").count()
    payload["device_limit"] = project.device_limit
    return payload


# ------------------------------------------------------------------ activation
def request_activation_key(project, data, ip=""):
    if project.license_policy == "CALENDAR":  # UNIVERSE: the activation key is internal and never issued to the customer; use devices/authorize
        raise IntegrationError("USE_DEVICE_AUTHORIZE", "This project authorises devices with devices/authorize; no activation key is issued.", 403)
    customer = verify_identity(project, data, ip)
    lic = customer.license
    if license_state(lic) not in ("ACTIVE",):
        raise IntegrationError("LICENSE_NOT_ACTIVE", f"The licence is {license_state(lic).lower().replace('_', ' ')}.", 403, {"license_state": license_state(lic)})
    now = timezone.now()
    limit = int(getattr(settings, "INTEGRATION_ACTIVATION_KEYS_PER_HOUR", 3))
    if IntegrationActivationKey.objects.filter(license=lic, created_at__gte=now - timedelta(hours=1)).count() >= limit:
        raise IntegrationError("RATE_LIMITED", "Too many activation keys were requested. Try again later.", 429)
    key = generate_activation_key(project.activation_key_length)
    ttl = int(getattr(settings, "INTEGRATION_ACTIVATION_KEY_MINUTES", 15))
    with transaction.atomic():
        IntegrationActivationKey.objects.filter(license=lic, used_at__isnull=True).update(used_at=now)  # an older unused key can no longer be used
        IntegrationActivationKey.objects.create(license=lic, key_hash=_hmac(f"{lic.pk}:{key}"), expires_at=now + timedelta(minutes=ttl))
    subject = f"{project.name} – Activation Key"
    text = (f"Dear {customer.name},\n\nYour activation key for {project.name} is: {key}\n\nIt is valid for {ttl} minutes and can be used once. "
            "If you did not request it, ignore this email.\n\nRegards,\nSai Infosys\nConnect. Simplify. Succeed.")
    status = mailer.deliver(subject, text, customer.email, html=mailer.render_html(subject, "Your one-time activation key.", [("Activation Key", key), ("Valid for", f"{ttl} minutes")]),
                            kind="int_activation", project=project.code, event_id=f"int-key-{lic.pk}-{secrets.token_hex(3)}")
    audit(project, "activation.requested", customer.user_id, ok=status != "failed", ip=ip, detail=status)
    if status == "failed":
        raise IntegrationError("EMAIL_FAILED", "The activation key could not be emailed. Please try again.", 502)
    return {"sent_to": mask_email(customer.email), "expires_in_seconds": ttl * 60, "email_status": status}


def _new_session(lic, device_id, device_name, project, reason=""):
    token = "nxt_" + secrets.token_urlsafe(32)
    session = IntegrationSession.objects.create(license=lic, token_hash=_sha(token), device_id=device_id, device_name=device_name, last_seen_at=timezone.now())
    return token, session


def _revoke_all(lic, reason, except_session=None):
    qs = lic.sessions.filter(status=IntegrationSession.ACTIVE)
    if except_session is not None:
        qs = qs.exclude(pk=except_session.pk)
    return qs.update(status=IntegrationSession.REVOKED, revoked_reason=reason, revoked_at=timezone.now())


def _record(project, lic, event, session=None, device_id=""):
    if project.usage_tracking:
        IntegrationUsageEvent.objects.create(project=project, license=lic, session=session, device_id=device_id, event_type=event,
                                             occurred_at=timezone.now(), event_id=secrets.token_hex(16))


def _session_body(token, session, lic):
    return {"session_token": token, "session_id": session.pk, "device_id": session.device_id, "license": license_payload(lic),
            "authorization": "ACTIVE", "revocation": "Server-side revocation is immediate; an offline client only learns of it when it next reconnects."}


def verify_activation(project, data, ip=""):
    device_id = str(data.get("device_id") or "").strip()
    device_name = str(data.get("device_name") or "").strip()[:150]
    if not device_id or len(device_id) > 120:
        raise IntegrationError("VALIDATION_ERROR", "device_id is required.", 422, {"fields": {"device_id": ["Required (max 120 characters)."]}})
    customer = verify_identity(project, data, ip)
    raw = re.sub(r"\D", "", str(data.get("activation_key") or ""))
    now, error, result = timezone.now(), None, None
    with transaction.atomic():
        lic = IntegrationLicense.objects.select_for_update().select_related("customer").get(pk=customer.license.pk)
        if license_state(lic) != "ACTIVE":
            raise IntegrationError("LICENSE_NOT_ACTIVE", f"The licence is {license_state(lic).lower().replace('_', ' ')}.", 403, {"license_state": license_state(lic)})
        key = IntegrationActivationKey.objects.select_for_update().filter(license=lic, used_at__isnull=True, expires_at__gt=now).order_by("-id").first()
        if not key or key.attempts >= MAX_KEY_ATTEMPTS:
            error = IntegrationError("ACTIVATION_KEY_INVALID", "The activation key is invalid or has expired. Request a new one.", 400)
        elif len(raw) != project.activation_key_length or not hmac.compare_digest(key.key_hash, _hmac(f"{lic.pk}:{raw}")):
            key.attempts += 1
            key.save(update_fields=["attempts"])
            error = IntegrationError("ACTIVATION_KEY_INVALID", "The activation key is invalid or has expired. Request a new one.", 400)
        else:
            others = lic.sessions.filter(status="ACTIVE").exclude(device_id=device_id)
            if others.count() >= project.device_limit:
                if project.transfer_policy == "DISABLED":
                    error = IntegrationError("TRANSFER_DISABLED", "This licence is active on another device and transfer is disabled for this project.", 403)
                else:  # all credentials verified: ask the customer to confirm instead of silently taking over
                    transfer_token = "nxx_" + secrets.token_urlsafe(24)
                    key.transfer_hash, key.pending_device_id, key.pending_device_name = _sha(transfer_token), device_id, device_name
                    key.pending_expires_at = now + timedelta(minutes=10)
                    key.save()
                    other = others.first()
                    error = IntegrationError("TRANSFER_CONFIRMATION_REQUIRED", "License Already Active on Another Device", 409, {
                        "title": "License Already Active on Another Device",
                        "message": "Your previous device session will be terminated and this device will become active. Do you want to continue?",
                        "actions": [{"id": "cancel", "label": "Cancel"}, {"id": "confirm", "label": "OK – Activate This Device"}],
                        "transfer_token": transfer_token, "expires_in_seconds": 600, "active_device_name": other.device_name})
            else:
                lic.sessions.filter(status="ACTIVE", device_id=device_id).update(  # the same device activating again replaces its own session
                    status=IntegrationSession.REVOKED, revoked_reason="reactivated_same_device", revoked_at=now)
                token, session = _new_session(lic, device_id, device_name, project)
                key.used_at = now
                key.save(update_fields=["used_at"])
                _record(project, lic, "DEVICE_ACTIVATION", session, device_id)
                result = _session_body(token, session, lic)
    if error:
        audit(project, "activation.verify", customer.user_id, ok=False, ip=ip, detail=error.code)
        raise error
    audit(project, "activation.verified", customer.user_id, ip=ip, detail=f"device={device_id}")
    mark_step(project, "activation_verify")
    return result


def confirm_transfer(project, data, ip=""):
    token = str(data.get("transfer_token") or "")
    confirm = data.get("confirm")
    if confirm not in (True, False):
        raise IntegrationError("VALIDATION_ERROR", "confirm must be true (OK – Activate This Device) or false (Cancel).", 422)
    customer = _find_customer(project, data.get("user_id"))
    key = IntegrationActivationKey.objects.filter(license=customer.license, transfer_hash=_sha(token)).first() if customer and token else None
    if not key:
        raise IntegrationError("INVALID_TRANSFER_TOKEN", "The transfer request is invalid or has already been handled.", 400)
    now = timezone.now()
    with transaction.atomic():
        lic = IntegrationLicense.objects.select_for_update().select_related("customer").get(pk=customer.license.pk)
        key = IntegrationActivationKey.objects.select_for_update().get(pk=key.pk)
        if key.used_at:  # already confirmed: idempotent, the new session is simply reported (its token was returned once)
            existing = lic.sessions.filter(status="ACTIVE", device_id=key.pending_device_id).first()
            if existing and confirm:
                return {"status": "ALREADY_TRANSFERRED", "transferred": True, "session_id": existing.pk, "device_id": existing.device_id, "authorization": "ACTIVE"}
            raise IntegrationError("INVALID_TRANSFER_TOKEN", "The transfer request is invalid or has already been handled.", 400)
        if not key.pending_expires_at or key.pending_expires_at <= now:
            raise IntegrationError("TRANSFER_EXPIRED", "The transfer request expired. Start activation again.", 410)
        if not confirm:
            key.transfer_hash, key.pending_device_id = "", ""
            key.save()
            audit(project, "transfer.cancelled", customer.user_id, ip=ip)
            return {"status": "CANCELLED", "transferred": False, "previous_device_still_authorized": True}
        if license_state(lic) != "ACTIVE":
            raise IntegrationError("LICENSE_NOT_ACTIVE", "The licence is no longer active.", 403)
        previous = list(lic.sessions.filter(status="ACTIVE"))
        _revoke_all(lic, "device_transfer")
        raw_token, session = _new_session(lic, key.pending_device_id, key.pending_device_name, project)
        key.used_at = now
        key.save(update_fields=["used_at"])
        _record(project, lic, "DEVICE_TRANSFER", session, session.device_id)
        body = _session_body(raw_token, session, lic)
        body.update(status="TRANSFERRED", transferred=True, revoked_sessions=[s.pk for s in previous])
    audit(project, "transfer.confirmed", customer.user_id, ip=ip,
          detail=f"from={','.join(p.device_name or p.device_id for p in previous)[:150]};to={(key.pending_device_name or key.pending_device_id)[:100]}")
    return body


# ------------------------------------------------------------------ sessions
def _session_for(project, token):
    return IntegrationSession.objects.select_related("license__customer").filter(token_hash=_sha(str(token or "")), license__customer__project=project).first()


def introspect(project, data):
    session = _session_for(project, data.get("session_token"))
    if not session:
        return {"active": False, "reason": "unknown_session"}
    lic = session.license
    state = license_state(lic)
    if session.status != IntegrationSession.ACTIVE:
        return {"active": False, "reason": session.revoked_reason or "revoked", "revoked_at": session.revoked_at}
    if state != "ACTIVE":
        return {"active": False, "reason": f"license_{state.lower()}", "license_state": state}
    session.last_seen_at = timezone.now()
    session.save(update_fields=["last_seen_at"])
    mark_step(project, "session_introspect")
    return {"active": True, "session_id": session.pk, "device_id": session.device_id, "user_id": lic.customer.user_id, "customer_id": lic.customer_id,
            "license_state": state, "expires_at": lic.expires_at}


def logout(project, data):
    session = _session_for(project, data.get("session_token"))
    if not session:
        raise IntegrationError("SESSION_NOT_FOUND", "Unknown session.", 404)
    if session.status == IntegrationSession.ACTIVE:
        session.status, session.revoked_reason, session.revoked_at = IntegrationSession.REVOKED, "logout", timezone.now()
        session.save(update_fields=["status", "revoked_reason", "revoked_at"])
        _record(project, session.license, "LOGOUT", session, session.device_id)
        audit(project, "session.logout", session.license.customer.user_id)
    return {"revoked": True, "session_id": session.pk}


# ------------------------------------------------------------------ usage
def record_usage(project, data):
    if not project.usage_tracking:
        raise IntegrationError("USAGE_TRACKING_DISABLED", "Usage tracking is disabled for this project.", 403)
    events = data.get("events") if isinstance(data.get("events"), list) else [data]
    if not 1 <= len(events) <= 100:
        raise IntegrationError("VALIDATION_ERROR", "Send 1-100 events.", 422)
    recorded = 0
    for ev in events:
        etype = str(ev.get("event_type") or "").upper()
        if etype not in USAGE_EVENTS:
            raise IntegrationError("VALIDATION_ERROR", f"event_type must be one of {', '.join(USAGE_EVENTS)}.", 422)
        session = _session_for(project, ev.get("session_token")) if ev.get("session_token") else None
        customer = session.license.customer if session else _find_customer(project, ev.get("user_id"))
        if not customer:
            raise IntegrationError("CUSTOMER_NOT_FOUND", "Identify the customer with session_token or user_id.", 404)
        when = timezone.now()
        if ev.get("occurred_at"):
            from django.utils.dateparse import parse_datetime
            parsed = parse_datetime(str(ev["occurred_at"]))
            if not parsed:
                raise IntegrationError("VALIDATION_ERROR", "occurred_at must be an ISO-8601 timestamp.", 422)
            when = parsed if timezone.is_aware(parsed) else timezone.make_aware(parsed)
            if when > timezone.now() + timedelta(minutes=5):
                when = timezone.now()
        event_id = str(ev.get("event_id") or "")[:100] or secrets.token_hex(16)
        if IntegrationUsageEvent.objects.filter(project=project, event_id=event_id).exists():
            continue  # a retry of an event already stored
        try:
            with transaction.atomic():
                IntegrationUsageEvent.objects.create(project=project, license=customer.license, session=session, device_id=str(ev.get("device_id") or (session.device_id if session else ""))[:120],
                                                     event_type=etype, occurred_at=when, event_id=event_id)
            recorded += 1
        except IntegrityError:
            continue
    mark_step(project, "usage_event")
    return {"recorded": recorded, "duplicates": len(events) - recorded}


# ------------------------------------------------------------------ admin actions
def approve_license(lic, license_type=None, actor=""):
    if lic.status != IntegrationLicense.PENDING:
        raise IntegrationError("INVALID_STATE", "Only a licence pending approval can be approved.", 409)
    grant(lic, license_type or lic.license_type)
    audit(lic.customer.project, "license.approved", lic.customer.user_id, actor=actor, detail=lic.license_type)
    return lic


# ------------------------------------------------------------------ staff licence management (Mothys Customers page)
def _lic_locked(lic):
    return IntegrationLicense.objects.select_for_update().select_related("customer__project").get(pk=lic.pk)


def extend_trial(lic, days, actor="", reason=""):
    try:
        days = int(days)
        if not 1 <= days <= 365:
            raise ValueError
    except (TypeError, ValueError):
        raise IntegrationError("VALIDATION_ERROR", "Enter 1-365 days.", 422, {"fields": {"days": ["Enter 1-365 days."]}})
    with transaction.atomic():
        lic = _lic_locked(lic)
        if lic.license_type != IntegrationLicense.TRIAL or lic.status not in (IntegrationLicense.ACTIVE,):
            raise IntegrationError("INVALID_STATE", "Only an active (or expired) Trial can be extended.", 409)
        now = timezone.now()
        old = lic.expires_at
        lic.expires_at = max(old or now, now) + timedelta(days=days)
        lic.save(update_fields=["expires_at"])
    fmt = lambda d: d.strftime("%d/%m/%Y") if d else "none"  # noqa: E731
    audit(lic.customer.project, "license.trial_extended", lic.customer.user_id, actor=actor,
          detail=f"+{days}d, old expiry {fmt(old)} -> new expiry {fmt(lic.expires_at)}" + (f", reason: {str(reason).strip()[:80]}" if reason else ""))
    return lic


def cancel_trial(lic, actor=""):
    with transaction.atomic():
        lic = _lic_locked(lic)
        if lic.license_type != IntegrationLicense.TRIAL or lic.status != IntegrationLicense.ACTIVE:
            raise IntegrationError("INVALID_STATE", "Only an active Trial can be cancelled.", 409)
        lic.status = IntegrationLicense.CANCELLED
        lic.save(update_fields=["status"])
        _revoke_all(lic, "trial_cancelled")
    audit(lic.customer.project, "license.trial_cancelled", lic.customer.user_id, actor=actor)
    return lic


def renew_license(lic, actor=""):
    with transaction.atomic():
        lic = _lic_locked(lic)
        if lic.license_type != IntegrationLicense.ONE_YEAR or lic.status != IntegrationLicense.ACTIVE:
            raise IntegrationError("INVALID_STATE", "Only an Annual licence can be renewed.", 409)
        now = timezone.now()
        previous = lic.expires_at
        lic.expires_at = _years_expiry(lic, max(lic.expires_at or now, now))
        lic.save(update_fields=["expires_at"])
        record_term(lic, "RENEWED", previous, actor, lic.customer.project.validity_years if lic.customer.project.license_policy == "CALENDAR" else 1)
    audit(lic.customer.project, "license.renewed", lic.customer.user_id, actor=actor)
    return lic


def set_license_type(lic, license_type, trial_days=None, actor="", years=None, custom_days=None, allow_custom=False):
    """allow_custom: UNIVERSE projects only (Trial | Lifetime | Yearly | Custom days). Legacy callers keep Trial / Annual / Lifetime."""
    allowed = (IntegrationLicense.TRIAL, IntegrationLicense.ONE_YEAR, IntegrationLicense.LIFETIME) + (("CUSTOM",) if allow_custom else ())
    if license_type not in allowed:
        raise IntegrationError("VALIDATION_ERROR", "Choose Trial, Lifetime, Yearly or Custom (Days)." if allow_custom else "Choose Trial, Annual or Lifetime.", 422)

    def _pos(v, name, top):
        try:
            n = int(str(v).strip())
            if not 1 <= n <= top:
                raise ValueError
            return n
        except (TypeError, ValueError):
            raise IntegrationError("VALIDATION_ERROR", f"{name} must be a whole number from 1 to {top}.", 422)
    if license_type == "CUSTOM":
        trial_days = _pos(custom_days, "Number of days", 3650)
    elif license_type == IntegrationLicense.TRIAL and trial_days not in (None, ""):
        trial_days = _pos(trial_days, "Trial days", 3650)
    elif license_type == IntegrationLicense.ONE_YEAR and years not in (None, ""):
        years = _pos(years, "Number of years", 10)
    with transaction.atomic():
        lic = _lic_locked(lic)
        if lic.customer.active is False:
            raise IntegrationError("INVALID_STATE", "Reactivate the customer first.", 409)
        grant(lic, license_type, days=int(trial_days) if trial_days else None, years=int(years) if years else None, actor=actor)
    audit(lic.customer.project, "license.type_set", lic.customer.user_id, actor=actor, detail=license_type)
    return lic


def restore_license(lic, actor=""):
    """License-only: lift a CANCELLED / SUSPENDED licence back to ACTIVE with its ORIGINAL validity. Refused when already expired (use Activate / Renew).
    Never touches the customer account, credentials or mapping."""
    with transaction.atomic():
        lic = _lic_locked(lic)
        if lic.status not in (IntegrationLicense.CANCELLED, IntegrationLicense.SUSPENDED):
            raise IntegrationError("INVALID_STATE", "Only a cancelled or suspended licence can be restored.", 409)
        if lic.expires_at and lic.expires_at <= timezone.now():
            raise IntegrationError("LICENSE_EXPIRED", "The licence validity has passed; use Activate License or Renew.", 409)
        lic.status = IntegrationLicense.ACTIVE
        lic.save(update_fields=["status"])
        _revoke_all(lic, "license_restored")
    audit(lic.customer.project, "license.restored", lic.customer.user_id, actor=actor)
    return lic


def expire_license(lic, actor=""):
    """Immediately end the licence (expires_at = now). Reversible with renew / set-license."""
    with transaction.atomic():
        lic = _lic_locked(lic)
        lic.expires_at = timezone.now()
        if lic.status == IntegrationLicense.PENDING:
            lic.status = IntegrationLicense.ACTIVE
        lic.save(update_fields=["expires_at", "status"])
        _revoke_all(lic, "license_expired")
    audit(lic.customer.project, "license.expired", lic.customer.user_id, actor=actor)
    return lic


def cancel_license(lic, actor=""):
    with transaction.atomic():
        lic = _lic_locked(lic)
        lic.status = IntegrationLicense.CANCELLED
        lic.save(update_fields=["status"])
        _revoke_all(lic, "license_cancelled")
    audit(lic.customer.project, "license.cancelled", lic.customer.user_id, actor=actor)
    return lic


def delete_customer(customer, actor=""):
    """Safe delete: revoke sessions, void activation keys / pending transfers, lock out, soft-delete. Audit, usage and sync history are retained.
    The row stays (tombstone) so legacy/GSTR2Tally fallback never re-lists it and the serial / User ID cannot be reissued."""
    with transaction.atomic():
        lic = getattr(customer, "license", None)
        if lic:
            _revoke_all(lic, "customer_deleted")
            lic.activation_keys.filter(used_at__isnull=True).update(expires_at=timezone.now(), transfer_hash="", pending_expires_at=None)
            lic.status = IntegrationLicense.CANCELLED
            lic.save(update_fields=["status"])
        customer.active, customer.deleted_at = False, timezone.now()
        customer.password_hash = make_password(secrets.token_urlsafe(24))
        customer.save(update_fields=["active", "deleted_at", "password_hash", "updated_at"])
    audit(customer.project, "customer.deleted", customer.user_id, actor=actor, detail="soft delete; access revoked; history retained")
    return customer


TOMBSTONE = "~del"


def is_permanently_deleted(customer):
    return str(customer.external_customer_id).startswith(TOMBSTONE)


def has_business_history(customer, ignore_paid=False):
    """Protected history = the project reported transactions/reports, a paid licence term was granted, or application usage was recorded.
    Only a customer with none of these may be deleted (and its identifiers released); otherwise Inactivate / Reactivate only.
    ignore_paid: a Superadmin may delete a customer whose only history is a paid licence term."""
    lic = getattr(customer, "license", None)
    paid = bool(not ignore_paid and lic and lic.renewals.exclude(license_type=IntegrationLicense.TRIAL).exists())
    used = bool(lic and customer.project.usage_protects_delete and lic.usage_events.exists())  # usage protects only where the project says so (GSTR001: login / heartbeat alone does not)
    return bool(customer.has_business_history or paid or used)


def reconcile_mappings(project, external_ids):
    """For a project to drop obsolete mappings: state of each external customer id as Nexus knows it."""
    out = {}
    for ext in [str(x).strip() for x in (external_ids or [])][:500]:
        c = IntegrationCustomer.objects.filter(project=project).filter(Q(external_customer_id=ext) | Q(external_customer_id__endswith=f"~{ext}")).order_by("-id").first()
        out[ext] = "UNKNOWN" if not c else "PURGED" if is_permanently_deleted(c) else "DELETED" if c.deleted_at else "ACTIVE"
    return {"results": out, "obsolete": [k for k, v in out.items() if v in ("PURGED", "UNKNOWN")]}


def permanent_delete_customer(customer, actor="", ignore_paid=False):
    """Explicit, Superadmin-only purge of a SOFT-deleted customer. The row, licence and audit trail stay as an anonymous tombstone, but every
    identifier that could block a fresh registration (external customer id, Tally serial / User ID, email, replayable idempotency records) is freed.
    The original identifiers are written to the audit trail. A soft-deleted customer is never purged silently, so repeated delete + register cannot reset a trial."""
    if not customer.deleted_at:
        raise IntegrationError("NOT_SOFT_DELETED", "Soft delete the customer first; only a deleted customer can be permanently deleted.", 409)
    if is_permanently_deleted(customer):
        raise IntegrationError("ALREADY_PURGED", "This customer was already permanently deleted.", 409)
    if has_business_history(customer, ignore_paid):
        raise IntegrationError("HISTORY_PROTECTED", "This customer has report / transaction history and cannot be permanently deleted. Inactivate the customer instead.", 409)
    original = f"external_id={customer.external_customer_id} serial={customer.serial_number} user_id={customer.user_id} email={customer.email}"
    pk = customer.pk
    with transaction.atomic():
        lic = getattr(customer, "license", None)
        if lic:
            _revoke_all(lic, "customer_purged")
            lic.activation_keys.all().update(expires_at=timezone.now(), transfer_hash="", pending_expires_at=None)
            lic.status = IntegrationLicense.CANCELLED
            lic.save(update_fields=["status"])
        from .models import IntegrationTrialLedger  # an admin delete is a deliberate reset: a re-registration gets a fresh trial
        IntegrationTrialLedger.objects.filter(project=customer.project, serial=customer.serial_number).delete()
        IntegrationTallyInfo.objects.filter(customer=customer).delete()
        from .models import IntegrationRegistration  # obsolete registration mapping: a fresh registration must not be blocked by it
        IntegrationRegistration.objects.filter(project=customer.project, external_customer_id=customer.external_customer_id).delete()
        for rec in IntegrationIdempotency.objects.filter(project=customer.project, endpoint="register"):  # a stale replay would return the purged registration
            if f'"customer_id": {pk},' in rec.response or f'"customer_id": {pk}}}' in rec.response:
                rec.delete()
        customer.external_customer_id = f"{TOMBSTONE}{pk}~{customer.external_customer_id}"[:100]
        customer.serial_number = customer.user_id = f"X{pk}"[:20]
        customer.email = f"purged-{pk}@purged.invalid"
        customer.active = False
        customer.password_hash = make_password(secrets.token_urlsafe(24))
        customer.save(update_fields=["external_customer_id", "serial_number", "user_id", "email", "active", "password_hash", "updated_at"])
    audit(customer.project, "customer.permanently_deleted", f"X{pk}", actor=actor, detail=original)
    return customer


def reconcile_orphan_registrations(project, external_id):
    """An APPROVED registration whose customer no longer exists (removed outside the normal delete) blocks a fresh registration forever.
    With no customer row and no protected history behind it (no surviving customer or tombstone flagged with history), the stale mapping is dropped."""
    from .models import IntegrationRegistration as Reg
    if not external_id:
        return 0
    if IntegrationCustomer.objects.filter(project=project, external_customer_id=external_id).exists():
        return 0
    if IntegrationCustomer.objects.filter(project=project, external_customer_id__endswith=f"~{external_id}", has_business_history=True).exists():
        raise IntegrationError("CUSTOMER_DELETED", "This customer has report / transaction history; ask a Nexus administrator to review the existing registration.", 409)
    with transaction.atomic():
        orphans = Reg.objects.filter(project=project, external_customer_id=external_id, status=Reg.APPROVED)
        orphans = [r for r in orphans if r.customer_id is None or not IntegrationCustomer.objects.filter(pk=r.customer_id).exists()]
        for r in orphans:
            audit(project, "registration.orphan_reconciled", external_id, actor="auto-reconcile", detail=f"registration {r.pk} had no customer")
            r.delete()
    return len(orphans)


def purge_stale_deleted(project, external_id="", serial="", email=""):
    """A soft-deleted customer WITHOUT protected history must not block an eligible fresh registration: its identifiers are released now
    (the tombstone keeps the licence and an audit row with the original identifiers). One WITH history stays protected (CUSTOMER_DELETED)."""
    q = Q(pk__in=[])
    if external_id:
        q |= Q(external_customer_id=external_id)
    if serial:
        q |= Q(serial_number=serial) | Q(user_id=serial)
    if email and not project.allow_shared_email:
        q |= Q(email=email)
    for old in IntegrationCustomer.objects.select_related("license", "project").filter(q, project=project, deleted_at__isnull=False):
        if is_permanently_deleted(old):
            continue
        if has_business_history(old):
            raise IntegrationError("CUSTOMER_DELETED", "This customer has report / usage history and was inactivated, not removed. Ask a Nexus administrator to reactivate the existing account.", 409, {"customer_id": old.pk})
        permanent_delete_customer(old, actor="release-on-register")


def restore_customer(customer, actor=""):
    """Undo a soft delete. Same record / User ID. Stays INACTIVE and the licence stays CANCELLED with its expiry untouched: the admin must review and
    reactivate / re-license explicitly. Returns the NEW temporary password (hash stored; old sessions stay revoked)."""
    if not customer.deleted_at:
        raise IntegrationError("INVALID_STATE", "This customer is not deleted.", 409)
    if is_permanently_deleted(customer):
        raise IntegrationError("PURGED", "This customer was permanently deleted and cannot be restored.", 409)
    from . import universe
    pw = universe.temp_password()
    with transaction.atomic():
        customer.deleted_at, customer.active = None, False
        customer.password_hash, customer.must_change_password = make_password(pw), False
        customer.failed_logins, customer.locked_until = 0, None
        customer.save(update_fields=["deleted_at", "active", "password_hash", "must_change_password", "failed_logins", "locked_until", "updated_at"])
    audit(customer.project, "customer.restored", customer.user_id, actor=actor, detail="restored inactive; licence review required")
    return pw


def set_customer_active(customer, active, actor=""):
    with transaction.atomic():
        customer.active = bool(active)
        customer.save(update_fields=["active", "updated_at"])
        if not active:
            _revoke_all(customer.license, "customer_inactivated")
    audit(customer.project, "customer.reactivated" if active else "customer.inactivated", customer.user_id, actor=actor)
    return customer


def edit_customer(customer, data, actor=""):
    clean = _clean_customer({"external_customer_id": customer.external_customer_id, **{k: data[k] for k in ("customer_name", "email", "contact_number") if k in data}}, require_all=False)
    if "email" in clean and not customer.project.allow_shared_email and IntegrationCustomer.objects.filter(project=customer.project, email=clean["email"]).exclude(pk=customer.pk).exists():
        raise IntegrationError("DUPLICATE_EMAIL", "Another customer of this product already uses this email address.", 409)
    for src, dst in (("customer_name", "name"), ("email", "email"), ("contact_number", "contact_number")):
        if src in clean:
            setattr(customer, dst, clean[src])
    customer.save()
    audit(customer.project, "customer.edited", customer.user_id, actor=actor)
    return customer
