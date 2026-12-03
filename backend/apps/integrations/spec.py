"""Single source of truth for the public contract: drives the OpenAPI JSON, the downloadable Markdown documentation, the
Integration screen and a test that every documented path really resolves. Nothing is documented here that is not routed."""
import json

VERSION = "1.0.0"
P = "MOTHYS"
SESSION = "nxt_example_session_token"
LIC = {"license_id": 12, "customer_id": 12, "license_type": "TRIAL", "state": "ACTIVE", "starts_at": "2026-11-17T09:00:00Z",
       "expires_at": "2026-12-17T09:00:00Z", "serial_number": "912345678", "user_id": "912345678"}

ENDPOINTS = [
    {"id": "devices_authorize", "method": "POST", "path": "devices/authorize", "summary": "UNIVERSE: authorise this device (single-device, confirmed transfer)", "idempotent": False,
     "description": "Verifies User ID + password + licence (an expired licence is denied with LICENSE_EXPIRED / HTTP 403 and no session) and authorises the device. If another device is active the answer is HTTP 409 TRANSFER_CONFIRMATION_REQUIRED (title: Account Already Active on Another System); show OK - Continue / Cancel, then call again with confirm_transfer true (OK: previous session revoked atomically, this device authorised) or false (Cancel: nothing changes). The internal activation key is never involved.  No first-login password change is required: log in with the emailed User ID and password.",
     "request": {"project_code": P, "user_id": "912345678", "password": "********", "device_id": "PC-OFFICE-01", "device_name": "Office PC", "confirm_transfer": None},
     "response": {"status": "AUTHORIZED|TRANSFERRED|CANCELLED", "authorized": True, "session_token": "nxt_...", "session_id": 7, "device_id": "PC-OFFICE-01", "offline_lease_seconds": 86400}},
    {"id": "tally_submit", "method": "POST", "path": "tally/submit", "summary": "UNIVERSE: submit Tally details for a pending registration", "idempotent": True,
     "description": "Secure connector path for Tally-required projects. Mandatory: serial (9 digits), edition, tss_active, license_admin. Optional: tss_expiry, virtual_user_limit, gateway_server, gstin (15-character GSTIN, validated when sent), company_name. The same keys can be mapped for Retry Verification as tally_<key> in the field mapping of the Tally License Details API. tss_active/tss_expiry describe the TSS subscription and are mandatory only when the project has TSS Verification Required = Yes (project setting; GSTR001 = No); otherwise they are optional and shown as Not Available when not sent. Serial, edition and license_admin are always mandatory. When verification succeeds for a registration pushed by the project, the 3-day trial starts at once and the credentials are emailed (HTTP 201, same body as customers/register). Without valid details the registration stays Pending Tally Verification (HTTP 202, license_issued false). Errors: REGISTRATION_NOT_FOUND 404, CUSTOMER_ALREADY_REGISTERED 409.",
     "request": {"project_code": P, "external_customer_id": "PMP-1001", "tally": {"serial": "756123456", "edition": "Gold", "tss_active": True, "license_admin": "Ravi", "tss_expiry": "2027-03-31", "gstin": "33ABCDE1234F1Z5", "company_name": "Sri Traders"}},
     "response": {"status": "REGISTERED", "customer_id": 12, "user_id": "756123456", "serial_number": "756123456", "license_type": "TRIAL", "license_state": "ACTIVE", "expires_at": "2026-12-04T09:00:00Z", "welcome_email": "accepted", "license_issued": True}, "http": 201},
    {"id": "register", "method": "POST", "path": "customers/register", "summary": "Register customer", "idempotent": True,
     "description": "Registration workflow (Universal projects). 1) Send the customer with the Tally details under `tally` (required when the project requires Tally verification: serial, edition, license_admin, tss_active; optional tss_expiry, gstin, company_name). 2) If Tally verification passes, Nexus immediately creates the customer, the 9-digit User ID (= Tally serial), a temporary password and an automatic 3-day TRIAL licence, and emails the credentials - no manual approval (HTTP 201 REGISTERED, license_issued true). 3) If Tally details are missing or invalid the answer is HTTP 202 PENDING_TALLY_VERIFICATION with `problems`: no customer, licence or credentials exist yet; resend via tally/submit or customers/register with the corrected `tally` (same external_customer_id) and the trial starts on success. Registrations placed on hold or rejected by an administrator are never auto-approved. Repeat calls with the same Idempotency-Key replay the first answer. Errors: CUSTOMER_ALREADY_REGISTERED 409, DUPLICATE_EMAIL 409, VALIDATION_ERROR 422. Paid licence types are activated afterwards in Nexus (Activate License).",
     "request": {"project_code": P, "external_customer_id": "MOTHYS-1001", "customer_name": "Kumar", "email": "kumar@example.com", "contact_number": "9876543210",
                 "tally": {"serial": "756123456", "edition": "Gold", "license_admin": "Ravi", "tss_active": True, "tss_expiry": "2027-03-31", "gstin": "33ABCDE1234F1Z5", "company_name": "Sri Traders"}},
     "response": {"status": "REGISTERED", "customer_id": 12, "user_id": "756123456", "serial_number": "756123456", "license_type": "TRIAL", "license_state": "ACTIVE", "expires_at": "2026-12-04T09:00:00Z", "welcome_email": "not_delivered|accepted|failed", "license_issued": True},
     "http": 201},
    {"id": "update", "method": "POST", "path": "customers/update", "summary": "Sync customer updates", "idempotent": False,
     "description": "event: CUSTOMER_UPDATED | EMAIL_CHANGED | CONTACT_UPDATED | CUSTOMER_INACTIVATED | CUSTOMER_REACTIVATED | LICENSE_STATUS_UPDATED. license_status may only be SUSPENDED or ACTIVE (lifting a suspension); a project can never grant a licence.",
     "request": {"project_code": P, "external_customer_id": "MOTHYS-1001", "event": "EMAIL_CHANGED", "email": "new@example.com"},
     "response": {"status": "SYNCED", "customer_id": 12, "changed": ["email"], "license_state": "ACTIVE"}},
    {"id": "import", "method": "POST", "path": "customers/import", "summary": "One-time bulk import (max 200 per call)", "idempotent": False,
     "description": "Registers many existing customers with the same rules as customers/register. Each row succeeds or fails independently; failures appear in the Failed Sync Report.",
     "request": {"project_code": P, "send_welcome_email": True, "customers": [{"external_customer_id": "MOTHYS-1001", "customer_name": "Kumar", "email": "kumar@example.com", "contact_number": "9876543210"}]},
     "response": {"imported": 1, "failed": 0, "results": [{"index": 0, "external_customer_id": "MOTHYS-1001", "ok": True, "serial_number": "912345678"}]}},
    {"id": "auth_verify", "method": "POST", "path": "auth/verify", "summary": "Verify customer credentials",
     "description": "Checks User ID + password (5 failures lock the account for 15 minutes). Does not create a device session. Send device_id to learn whether this device already holds the licence: device_authorized=true means log in again with no activation key and no transfer.",
     "request": {"project_code": P, "user_id": "912345678", "password": "Temp-Pass-1", "device_id": "PC-A1B2"},
     "response": {"verified": True, "device_authorized": False, "session_id": None, "customer_id": 12, "external_customer_id": "MOTHYS-1001", "user_id": "912345678", "name": "Kumar", "email": "kumar@example.com", "must_change_password": True, "license": LIC, "active_devices": 0}},
    {"id": "change_password", "method": "POST", "path": "auth/change-password", "summary": "Change password (voluntary)",
     "description": "One endpoint for every Universal project. Send it as an AES-256-GCM encrypted envelope (mandatory in production; ask the Nexus administrator for the key and the protocol document CHANGE-PASSWORD-API.md); the example shows the payload that is encrypted. new_password: min 8 characters, different from the current one. Success revokes all sessions of this account only; the customer logs in again with the new password. The response also carries top-level success, code (PASSWORD_CHANGED) and message. Errors: INVALID_CURRENT_PASSWORD 400 (counts towards the lock-out), INVALID_NEXUS_ACCOUNT 400, UNAUTHORIZED 401, ACCOUNT_INACTIVE 403, PROJECT_MISMATCH 403, USER_NOT_FOUND 404, VALIDATION_ERROR 422, ACCOUNT_LOCKED 423, REPLAY_REQUEST 409, RATE_LIMIT_EXCEEDED 429, NEXUS_OPERATION_FAILED 502, NEXUS_UNAVAILABLE 503.",
     "request": {"project_code": P, "user_id": "912345678", "current_password": "Temp-Pass-1", "new_password": "MyNewPass#9"}, "response": {"changed": True, "sessions_revoked": 1, "login_required": True}},
    {"id": "forgot_password", "method": "POST", "path": "auth/forgot-password", "summary": "Forgot password: email a one-time code",
     "description": "Identify the account with user_id (User ID / Tally Serial) or the registered email. If an email is shared by several accounts, user_id is required. A 6-digit code is emailed (valid 10 minutes, single use, max 3 sends per hour; 429 RATE_LIMITED beyond). The answer is identical for unknown accounts and the code is never returned.",
     "request": {"project_code": P, "user_id": "912345678", "email": "kumar@example.com"}, "response": {"sent": True, "expires_in_seconds": 600, "code_length": 6}},
    {"id": "reset_password", "method": "POST", "path": "auth/reset-password", "summary": "Reset password with the emailed code",
     "description": "Same account identification as forgot-password. After 5 wrong codes the code is dead. Success revokes all sessions; the customer logs in with the new password (min 8 characters). Errors: RESET_CODE_INVALID 400, VALIDATION_ERROR 422.",
     "request": {"project_code": P, "user_id": "912345678", "reset_code": "123456", "new_password": "MyNewPass#9"}, "response": {"reset": True}},
    {"id": "reconcile", "method": "POST", "path": "customers/reconcile", "summary": "Reconcile obsolete customer mappings",
     "description": "Send up to 500 external_customer_ids. Each is answered ACTIVE | DELETED | PURGED | UNKNOWN; `obsolete` lists PURGED/UNKNOWN ids the project should drop so the customer can register afresh. customers/update also accepts has_transaction_history:true, after which Nexus refuses permanent deletion (inactivate only).",
     "request": {"project_code": P, "external_customer_ids": ["GSTR-1001"]}, "response": {"results": {"GSTR-1001": "PURGED"}, "obsolete": ["GSTR-1001"]}},
    {"id": "license_validate", "method": "POST", "path": "licenses/validate", "summary": "Validate license",
     "description": "Identify the customer with user_id, serial_number or external_customer_id. state: ACTIVE | EXPIRED | PENDING_APPROVAL | SUSPENDED | INACTIVE.",
     "request": {"project_code": P, "user_id": "912345678"}, "response": {**LIC, "valid": True, "active_devices": 1, "device_limit": 1}},
    {"id": "activation_request", "method": "POST", "path": "activation/request", "summary": "Request activation key",
     "description": "Identify the customer with user_id plus EITHER the registered email OR the password (a wrong email counts as a failed attempt). Emails a one-time 9-digit key to the registered address (valid 15 minutes, 3 requests/hour). The key is never returned by the API.",
     "request": {"project_code": P, "user_id": "912345678", "email": "kumar@example.com"}, "response": {"sent_to": "ku***@example.com", "expires_in_seconds": 900, "email_status": "accepted"}},
    {"id": "activation_verify", "method": "POST", "path": "activation/verify", "summary": "Verify activation key / activate device",
     "description": "Success returns a session. If another device holds the licence the answer is HTTP 409 TRANSFER_CONFIRMATION_REQUIRED with a transfer_token; call devices/transfer/confirm next.",
     "request": {"project_code": P, "user_id": "912345678", "email": "kumar@example.com", "activation_key": "123456789", "device_id": "PC-A1B2", "device_name": "Office PC"},
     "response": {"session_token": SESSION, "session_id": 7, "device_id": "PC-A1B2", "license": LIC, "authorization": "ACTIVE"},
     "conflict": {"title": "License Already Active on Another Device", "message": "Your previous device session will be terminated and this device will become active. Do you want to continue?", "actions": [{"id": "cancel", "label": "Cancel"}, {"id": "confirm", "label": "OK – Activate This Device"}], "transfer_token": "nxx_example", "expires_in_seconds": 600, "active_device_name": "Office PC"}},
    {"id": "transfer_confirm", "method": "POST", "path": "devices/transfer/confirm", "summary": "Confirm or cancel device transfer",
     "description": "confirm=true revokes the old device's sessions immediately, activates this device and returns its session token. confirm=false changes nothing. Repeating a completed confirmation returns ALREADY_TRANSFERRED (the token is only ever returned once).",
     "request": {"project_code": P, "user_id": "912345678", "transfer_token": "nxx_example", "confirm": True},
     "response": {"status": "TRANSFERRED", "transferred": True, "session_token": SESSION, "session_id": 8, "device_id": "PC-C3D4", "revoked_sessions": [7], "license": LIC, "authorization": "ACTIVE"}},
    {"id": "session_introspect", "method": "POST", "path": "sessions/introspect", "summary": "Validate active session",
     "description": "Call on every protected request (or cache for <= 60 s). active=false means reject: reason is revoked-by-transfer, logout, license_expired, license_suspended, customer_inactivated or unknown_session.",
     "request": {"project_code": P, "session_token": SESSION}, "response": {"active": True, "session_id": 7, "device_id": "PC-A1B2", "user_id": "912345678", "customer_id": 12, "license_state": "ACTIVE", "expires_at": "2026-12-17T09:00:00Z"}},
    {"id": "logout", "method": "POST", "path": "sessions/logout", "summary": "Revoke / logout session",
     "request": {"project_code": P, "session_token": SESSION}, "response": {"revoked": True, "session_id": 7}},
    {"id": "usage", "method": "POST", "path": "usage/events", "summary": "Record application usage", "idempotent": False,
     "description": "event_type: APP_OPEN | LOGIN | HEARTBEAT | LOGOUT | DEVICE_ACTIVATION | DEVICE_TRANSFER. Send session_token or user_id. event_id makes retries safe. Up to 100 events via `events`.",
     "request": {"project_code": P, "session_token": SESSION, "event_type": "HEARTBEAT", "event_id": "evt-0001", "occurred_at": "2026-11-17T09:30:00Z"}, "response": {"recorded": 1, "duplicates": 0}},
    {"id": "config", "method": "GET", "path": "projects/{project_code}/config", "summary": "Retrieve safe integration configuration",
     "description": "Never includes secrets.", "request": None,
     "response": {"project_code": P, "name": "Mothys Inventory Management", "status": "SETUP_PENDING", "serial_length": 9, "activation_key_length": 9, "device_limit": 1, "transfer_policy": "SELF", "trial_days": 30, "default_license_type": "TRIAL", "api_version": VERSION}},
]

ERRORS = [
    ("UNAUTHENTICATED", 401, "Missing or wrong X-Client-Id / X-Client-Secret."), ("INTEGRATION_DISABLED", 403, "The integration is disabled in Nexus."),
    ("PROJECT_MISMATCH", 403, "project_code does not belong to these credentials."), ("RATE_LIMITED", 429, "Too many requests; retry later."),
    ("INVALID_JSON", 400, "Body is not valid JSON."), ("VALIDATION_ERROR", 422, "Field errors are in error.fields."),
    ("IDEMPOTENCY_KEY_REUSED", 422, "Same Idempotency-Key with a different body."), ("CUSTOMER_ALREADY_REGISTERED", 409, "external_customer_id already registered."),
    ("DUPLICATE_EMAIL", 409, "Email already used by another customer of the project."), ("CUSTOMER_NOT_FOUND", 404, "No such customer."),
    ("INVALID_CREDENTIALS", 401, "Wrong User ID or password."), ("ACCOUNT_LOCKED", 423, "Locked after repeated failures; see retry_after_seconds."),
    ("LICENSE_NOT_ACTIVE", 403, "Licence is pending approval, expired, suspended or the customer is inactive."),
    ("ACTIVATION_KEY_INVALID", 400, "Wrong, used or expired activation key."), ("TRANSFER_CONFIRMATION_REQUIRED", 409, "Licence active on another device; confirm via devices/transfer/confirm."),
    ("TRANSFER_DISABLED", 403, "Device transfer is disabled for the project."), ("INVALID_TRANSFER_TOKEN", 400, "Unknown, used or cancelled transfer token."),
    ("TRANSFER_EXPIRED", 410, "Transfer confirmation window (10 min) elapsed."), ("SESSION_NOT_FOUND", 404, "Unknown session token."),
    ("USAGE_TRACKING_DISABLED", 403, "Usage tracking is off for the project."), ("LICENSE_STATUS_NOT_ALLOWED", 422, "Sync cannot grant a licence."),
    ("INVALID_CURRENT_PASSWORD", 400, "change-password: wrong current password."), ("INVALID_NEXUS_ACCOUNT", 400, "change-password: the account cannot sign in with a password."),
    ("UNAUTHORIZED", 401, "change-password: missing or wrong API credentials."), ("ACCOUNT_INACTIVE", 403, "change-password: the account is inactive."),
    ("USER_NOT_FOUND", 404, "change-password: no such User ID in this project."), ("NEXUS_OPERATION_FAILED", 502, "change-password: unexpected failure; nothing changed."),
    ("NEXUS_UNAVAILABLE", 503, "change-password: Nexus database unavailable."),
    ("REPLAY_REQUEST", 409, "change-password: request_id or nonce already used."), ("RATE_LIMIT_EXCEEDED", 429, "change-password: too many attempts."),
    ("EMAIL_FAILED", 502, "The activation email could not be sent."), ("SERIAL_EXHAUSTED", 503, "No free serial number."),
]


def for_project(value, code):
    """Examples are written with the MOTHYS code; documentation for another project must show that project's code only."""
    if not code or code == P:
        return value
    if isinstance(value, str):
        return value.replace(P, code)
    if isinstance(value, dict):
        return {k: for_project(v, code) for k, v in value.items()}
    if isinstance(value, list):
        return [for_project(v, code) for v in value]
    return value


def base_url(request_base):
    return request_base.rstrip("/") + "/integrations/v1/"


def openapi(api_base, project_code=None):
    paths = {}
    for e in for_project(ENDPOINTS, project_code):
        path = "/" + e["path"]
        op = {"summary": e["summary"], "operationId": e["id"], "security": [{"ClientId": [], "ClientSecret": []}], "tags": ["Universal Licensing"],
              "responses": {str(e.get("http", 200)): {"description": "Success", "content": {"application/json": {"example": {"ok": True, "data": e["response"], "request_id": "…"}}}},
                            "default": {"description": "Error", "content": {"application/json": {"example": {"ok": False, "error": {"code": "VALIDATION_ERROR", "message": "…"}, "request_id": "…"}}}}}}
        if e.get("description"):
            op["description"] = e["description"]
        if e.get("conflict"):
            op["responses"]["409"] = {"description": "Transfer confirmation required", "content": {"application/json": {"example": {"ok": False, "error": {"code": "TRANSFER_CONFIRMATION_REQUIRED", **e["conflict"]}}}}}
        if e["method"] == "GET":
            op["parameters"] = [{"name": "project_code", "in": "path", "required": True, "schema": {"type": "string"}}]
        else:
            op["requestBody"] = {"required": True, "content": {"application/json": {"schema": {"type": "object"}, "example": e["request"]}}}
            if e.get("idempotent"):
                op["parameters"] = [{"name": "Idempotency-Key", "in": "header", "required": False, "schema": {"type": "string", "maxLength": 100}}]
        paths[path] = {e["method"].lower(): op}
    return {
        "openapi": "3.0.3", "info": {"title": "Sai Infosys Nexus – Universal Licensing API", "version": VERSION,
                                     "description": "Server-to-server API. Authenticate with X-Client-Id and X-Client-Secret. Never call from a browser."},
        "servers": [{"url": base_url(api_base)}], "paths": paths,
        "components": {"securitySchemes": {"ClientId": {"type": "apiKey", "in": "header", "name": "X-Client-Id"}, "ClientSecret": {"type": "apiKey", "in": "header", "name": "X-Client-Secret"}}},
        "x-error-codes": [{"code": c, "http": s, "meaning": m} for c, s, m in ERRORS],
    }


def markdown(api_base, project=None):
    base = base_url(api_base)
    code = project.code if project else "<PROJECT_CODE>"
    out = [f"# Nexus Universal Licensing API v{VERSION}" + (f" – {project.name}" if project else ""), "",
           f"Base URL: `{base}`  (HTTPS only in production; the secret is NEVER put in browser/React code)", f"Project code: `{code}`", "",
           "## Authentication", "Every call carries two headers issued in Nexus (Project Management → API Integration). The secret is shown once; store it as a server environment variable.", "",
           "```", "X-Client-Id: <client id>", "X-Client-Secret: <api secret>", "Content-Type: application/json", "```", "",
           "Credentials are scoped: `project_code` must match the credentials. Rate limit: 300 requests/minute per client.", "",
           "## Response format", "```json", json.dumps({"ok": True, "data": {"...": "..."}, "request_id": "a1b2…"}, indent=2), json.dumps({"ok": False, "error": {"code": "VALIDATION_ERROR", "message": "…", "fields": {}}, "request_id": "a1b2…"}, indent=2), "```", ""]
    for e in for_project(ENDPOINTS, project.code if project else None):
        out += [f"## {e['summary']}", f"`{e['method']} {base}{e['path']}`", ""]
        if e.get("description"):
            out += [e["description"], ""]
        if e.get("idempotent"):
            out += ["Supports the `Idempotency-Key` header.", ""]
        if e["request"] is not None:
            out += ["Request:", "```json", json.dumps(e["request"], indent=2), "```"]
        out += [f"Response ({e.get('http', 200)}):", "```json", json.dumps({"ok": True, "data": e["response"]}, indent=2), "```"]
        if e.get("conflict"):
            out += ["Transfer confirmation (409):", "```json", json.dumps({"ok": False, "error": {"code": "TRANSFER_CONFIRMATION_REQUIRED", **e["conflict"]}}, indent=2), "```"]
        out.append("")
    out += ["## Error codes", "| Code | HTTP | Meaning |", "|---|---|---|"] + [f"| {c} | {s} | {m} |" for c, s, m in ERRORS]
    out += ["", "## Offline clients", "Revocation on the server is immediate: the next `sessions/introspect` returns `active:false`. A client that is offline keeps its local login only until it reconnects; call introspect on reconnect and on every protected request."]
    return "\n".join(out)
