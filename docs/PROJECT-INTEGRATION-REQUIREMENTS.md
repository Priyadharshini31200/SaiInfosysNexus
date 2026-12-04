# Connecting a project to Sai Infosys Nexus

For the development team of a project that integrates with Nexus Universal. `MOTHYS` in the examples stands for your own project code.

## 1. What you receive from Nexus

| Item | Notes |
|---|---|
| Base URL | `https://<nexus-host>/nexus/api` followed by `/integrations/v1/...` |
| Project code | For example `MOTHYS` or `GSTR001` |
| Client ID and API secret | Sent as `X-Client-Id` and `X-Client-Secret`. Store on your server only |
| Encryption key and key id | For `auth/change-password` only. See `CHANGE-PASSWORD-API.md` |

## 2. What Nexus needs from you

| # | Item | When |
|---|---|---|
| 1 | Project name, developer name and developer email | Always |
| 2 | Production frontend URL and backend API URL (HTTPS, publicly reachable), health path | Always |
| 3 | Framework and your own sign-in method | Always |
| 4 | Is Tally verification required? Is TSS verification required? | Always |
| 5 | How customers reach Nexus: you push (call `customers/register`) or Nexus pulls (section 4) | Always |
| 6 | Licence rules: trial days, licence types, devices per licence, device transfer allowed | Always |
| 7 | May several customers share one email address? | Always |
| 8 | Existing customers to import: count and a sample record | If you have customers |
| 9 | Do you already call `auth/change-password` with plain JSON? | Always |
| 10 | Customer List API details and its credential | Pull only |
| 11 | Tally License Details API path and query parameter name | Tally projects where Nexus reads the details |

Send credentials through a secure channel, never in a document, chat group or repository.

## 3. Common rules for calls to Nexus

- Server to server over HTTPS only. Never call from a browser or ship the secret in a desktop app.
- Headers: `X-Client-Id`, `X-Client-Secret`, `Content-Type: application/json`.
- Every POST body contains `project_code`, matching your credentials.
- Default limit: 300 requests per minute per Client ID.
- Success: `{"ok": true, "data": {...}, "request_id": "..."}`. Error: `{"ok": false, "error": {"code": "...", "message": "..."}, "request_id": "..."}`.
- `auth/change-password` is different: its body is encrypted and its answer adds `success`, `code` and `message`.
- The integration becomes ACTIVE only after your backend has really called: register, auth/verify, activation/verify, sessions/introspect and usage/events. Ask Nexus how this applies if your project authorises devices with `devices/authorize` instead of activation keys.

## 4. APIs you expose to Nexus (pull and Tally lookup only)

Skip this section if you only push customers to Nexus.

Requirements: REST with JSON, HTTPS, public address, no redirects, answer within 10 seconds, at most 5 MB. Authentication can be Bearer token, API key header, Basic, OAuth2 client credentials, a login-token or static-header scheme, or none (not recommended).

### 4.1 Customer List API (GET or POST, path of your choice, for example `/customers`)

Pagination: none, page (`?page=1&page_size=100`) or offset. Parameters of a POST are also sent in the query string. Field names can differ from these; Nexus maps them.

```json
{
  "data": {
    "items": [
      {
        "external_customer_id": "PMP-1001",
        "customer_name": "Kumar",
        "email": "kumar@example.com",
        "contact_number": "9876543210",
        "company_name": "Sri Traders",
        "address": "Madurai",
        "gstin": "33ABCDE1234F1Z5"
      }
    ]
  }
}
```

Required: `external_customer_id` (unique and never reused), `customer_name`, `email`, `contact_number`. The others are optional.

### 4.2 Tally License Details API (GET or POST, per customer)

Nexus sends your customer id in the query string, by default `?customer_id=PMP-1001`.

```json
{
  "data": {
    "serial": "756123456",
    "edition": "Gold",
    "tss_active": true,
    "license_admin": "Ravi",
    "tss_expiry": "2027-03-31",
    "virtual_user_limit": 5,
    "gateway_server": "",
    "gstin": "33ABCDE1234F1Z5",
    "company_name": "Sri Traders",
    "customer_email": "kumar@example.com",
    "external_customer_id": "PMP-1001"
  }
}
```

Required: `serial` (9 digits), `edition`, `license_admin`, and `tss_active` when TSS verification is required.

## 5. APIs you call on Nexus

| Method | Path under `/integrations/v1/` | Purpose |
|---|---|---|
| POST | `devices/authorize` | UNIVERSE: authorise this device (single-device, confirmed transfer) |
| POST | `tally/submit` | UNIVERSE: submit Tally details for a pending registration |
| POST | `customers/register` | Register customer |
| POST | `customers/update` | Sync customer updates |
| POST | `customers/import` | One-time bulk import (max 200 per call) |
| POST | `auth/verify` | Verify customer credentials |
| POST | `auth/change-password` | Change password (voluntary) |
| POST | `auth/forgot-password` | Forgot password: email a one-time code |
| POST | `auth/reset-password` | Reset password with the emailed code |
| POST | `customers/reconcile` | Reconcile obsolete customer mappings |
| POST | `licenses/validate` | Validate license |
| POST | `activation/request` | Request activation key |
| POST | `activation/verify` | Verify activation key / activate device |
| POST | `devices/transfer/confirm` | Confirm or cancel device transfer |
| POST | `sessions/introspect` | Validate active session |
| POST | `sessions/logout` | Revoke / logout session |
| POST | `usage/events` | Record application usage |
| GET | `projects/{project_code}/config` | Retrieve safe integration configuration |

### 5.1 UNIVERSE: authorise this device (single-device, confirmed transfer)

`POST /integrations/v1/devices/authorize`

Verifies User ID + password + licence (an expired licence is denied with LICENSE_EXPIRED / HTTP 403 and no session) and authorises the device. If another device is active the answer is HTTP 409 TRANSFER_CONFIRMATION_REQUIRED (title: Account Already Active on Another System); show OK - Continue / Cancel, then call again with confirm_transfer true (OK: previous session revoked atomically, this device authorised) or false (Cancel: nothing changes). The internal activation key is never involved.  No first-login password change is required: log in with the emailed User ID and password.

Request:

```json
{
  "project_code": "MOTHYS",
  "user_id": "912345678",
  "password": "********",
  "device_id": "PC-OFFICE-01",
  "device_name": "Office PC",
  "confirm_transfer": null
}
```

Response `data` (HTTP 200):

```json
{
  "status": "AUTHORIZED|TRANSFERRED|CANCELLED",
  "authorized": true,
  "session_token": "nxt_...",
  "session_id": 7,
  "device_id": "PC-OFFICE-01",
  "offline_lease_seconds": 86400
}
```

### 5.2 UNIVERSE: submit Tally details for a pending registration

`POST /integrations/v1/tally/submit`

Secure connector path for Tally-required projects. Mandatory: serial (9 digits), edition, tss_active, license_admin. Optional: tss_expiry, virtual_user_limit, gateway_server, gstin (15-character GSTIN, validated when sent), company_name. The same keys can be mapped for Retry Verification as tally_<key> in the field mapping of the Tally License Details API. tss_active/tss_expiry describe the TSS subscription and are mandatory only when the project has TSS Verification Required = Yes (project setting; GSTR001 = No); otherwise they are optional and shown as Not Available when not sent. Serial, edition and license_admin are always mandatory. When verification succeeds for a registration pushed by the project, the 3-day trial starts at once and the credentials are emailed (HTTP 201, same body as customers/register). Without valid details the registration stays Pending Tally Verification (HTTP 202, license_issued false). Errors: REGISTRATION_NOT_FOUND 404, CUSTOMER_ALREADY_REGISTERED 409.

Request:

```json
{
  "project_code": "MOTHYS",
  "external_customer_id": "PMP-1001",
  "tally": {
    "serial": "756123456",
    "edition": "Gold",
    "tss_active": true,
    "license_admin": "Ravi",
    "tss_expiry": "2027-03-31",
    "gstin": "33ABCDE1234F1Z5",
    "company_name": "Sri Traders"
  }
}
```

Response `data` (HTTP 201):

```json
{
  "status": "REGISTERED",
  "customer_id": 12,
  "user_id": "756123456",
  "serial_number": "756123456",
  "license_type": "TRIAL",
  "license_state": "ACTIVE",
  "expires_at": "2026-12-04T09:00:00Z",
  "welcome_email": "accepted",
  "license_issued": true
}
```

### 5.3 Register customer

`POST /integrations/v1/customers/register`

Registration workflow (Universal projects). 1) Send the customer with the Tally details under `tally` (required when the project requires Tally verification: serial, edition, license_admin, tss_active; optional tss_expiry, gstin, company_name). 2) If Tally verification passes, Nexus immediately creates the customer, the 9-digit User ID (= Tally serial), a temporary password and an automatic 3-day TRIAL licence, and emails the credentials - no manual approval (HTTP 201 REGISTERED, license_issued true). 3) If Tally details are missing or invalid the answer is HTTP 202 PENDING_TALLY_VERIFICATION with `problems`: no customer, licence or credentials exist yet; resend via tally/submit or customers/register with the corrected `tally` (same external_customer_id) and the trial starts on success. Registrations placed on hold or rejected by an administrator are never auto-approved. Repeat calls with the same Idempotency-Key replay the first answer. Errors: CUSTOMER_ALREADY_REGISTERED 409, DUPLICATE_EMAIL 409, VALIDATION_ERROR 422. Paid licence types are activated afterwards in Nexus (Activate License).

Request:

```json
{
  "project_code": "MOTHYS",
  "external_customer_id": "MOTHYS-1001",
  "customer_name": "Kumar",
  "email": "kumar@example.com",
  "contact_number": "9876543210",
  "tally": {
    "serial": "756123456",
    "edition": "Gold",
    "license_admin": "Ravi",
    "tss_active": true,
    "tss_expiry": "2027-03-31",
    "gstin": "33ABCDE1234F1Z5",
    "company_name": "Sri Traders"
  }
}
```

Response `data` (HTTP 201):

```json
{
  "status": "REGISTERED",
  "customer_id": 12,
  "user_id": "756123456",
  "serial_number": "756123456",
  "license_type": "TRIAL",
  "license_state": "ACTIVE",
  "expires_at": "2026-12-04T09:00:00Z",
  "welcome_email": "not_delivered|accepted|failed",
  "license_issued": true
}
```

### 5.4 Sync customer updates

`POST /integrations/v1/customers/update`

event: CUSTOMER_UPDATED | EMAIL_CHANGED | CONTACT_UPDATED | CUSTOMER_INACTIVATED | CUSTOMER_REACTIVATED | LICENSE_STATUS_UPDATED. license_status may only be SUSPENDED or ACTIVE (lifting a suspension); a project can never grant a licence.

Request:

```json
{
  "project_code": "MOTHYS",
  "external_customer_id": "MOTHYS-1001",
  "event": "EMAIL_CHANGED",
  "email": "new@example.com"
}
```

Response `data` (HTTP 200):

```json
{
  "status": "SYNCED",
  "customer_id": 12,
  "changed": [
    "email"
  ],
  "license_state": "ACTIVE"
}
```

### 5.5 One-time bulk import (max 200 per call)

`POST /integrations/v1/customers/import`

Registers many existing customers with the same rules as customers/register. Each row succeeds or fails independently; failures appear in the Failed Sync Report.

Request:

```json
{
  "project_code": "MOTHYS",
  "send_welcome_email": true,
  "customers": [
    {
      "external_customer_id": "MOTHYS-1001",
      "customer_name": "Kumar",
      "email": "kumar@example.com",
      "contact_number": "9876543210"
    }
  ]
}
```

Response `data` (HTTP 200):

```json
{
  "imported": 1,
  "failed": 0,
  "results": [
    {
      "index": 0,
      "external_customer_id": "MOTHYS-1001",
      "ok": true,
      "serial_number": "912345678"
    }
  ]
}
```

### 5.6 Verify customer credentials

`POST /integrations/v1/auth/verify`

Checks User ID + password (5 failures lock the account for 15 minutes). Does not create a device session. Send device_id to learn whether this device already holds the licence: device_authorized=true means log in again with no activation key and no transfer.

Request:

```json
{
  "project_code": "MOTHYS",
  "user_id": "912345678",
  "password": "Temp-Pass-1",
  "device_id": "PC-A1B2"
}
```

Response `data` (HTTP 200):

```json
{
  "verified": true,
  "device_authorized": false,
  "session_id": null,
  "customer_id": 12,
  "external_customer_id": "MOTHYS-1001",
  "user_id": "912345678",
  "name": "Kumar",
  "email": "kumar@example.com",
  "must_change_password": true,
  "license": {
    "license_id": 12,
    "customer_id": 12,
    "license_type": "TRIAL",
    "state": "ACTIVE",
    "starts_at": "2026-11-17T09:00:00Z",
    "expires_at": "2026-12-17T09:00:00Z",
    "serial_number": "912345678",
    "user_id": "912345678"
  },
  "active_devices": 0
}
```

### 5.7 Change password (voluntary)

`POST /integrations/v1/auth/change-password`

One endpoint for every Universal project. Send it as an AES-256-GCM encrypted envelope (mandatory in production; ask the Nexus administrator for the key and the protocol document CHANGE-PASSWORD-API.md); the example shows the payload that is encrypted. new_password: min 8 characters, different from the current one. Success revokes all sessions of this account only; the customer logs in again with the new password. The response also carries top-level success, code (PASSWORD_CHANGED) and message. Errors: INVALID_CURRENT_PASSWORD 400 (counts towards the lock-out), INVALID_NEXUS_ACCOUNT 400, UNAUTHORIZED 401, ACCOUNT_INACTIVE 403, PROJECT_MISMATCH 403, USER_NOT_FOUND 404, VALIDATION_ERROR 422, ACCOUNT_LOCKED 423, REPLAY_REQUEST 409, RATE_LIMIT_EXCEEDED 429, NEXUS_OPERATION_FAILED 502, NEXUS_UNAVAILABLE 503.

Request (the payload to encrypt):

```json
{
  "project_code": "MOTHYS",
  "user_id": "912345678",
  "current_password": "Temp-Pass-1",
  "new_password": "MyNewPass#9"
}
```

Response `data` (HTTP 200):

```json
{
  "changed": true,
  "sessions_revoked": 1,
  "login_required": true
}
```

### 5.8 Forgot password: email a one-time code

`POST /integrations/v1/auth/forgot-password`

Identify the account with user_id (User ID / Tally Serial) or the registered email. If an email is shared by several accounts, user_id is required. A 6-digit code is emailed (valid 10 minutes, single use, max 3 sends per hour; 429 RATE_LIMITED beyond). The answer is identical for unknown accounts and the code is never returned.

Request:

```json
{
  "project_code": "MOTHYS",
  "user_id": "912345678",
  "email": "kumar@example.com"
}
```

Response `data` (HTTP 200):

```json
{
  "sent": true,
  "expires_in_seconds": 600,
  "code_length": 6
}
```

### 5.9 Reset password with the emailed code

`POST /integrations/v1/auth/reset-password`

Same account identification as forgot-password. After 5 wrong codes the code is dead. Success revokes all sessions; the customer logs in with the new password (min 8 characters). Errors: RESET_CODE_INVALID 400, VALIDATION_ERROR 422.

Request:

```json
{
  "project_code": "MOTHYS",
  "user_id": "912345678",
  "reset_code": "123456",
  "new_password": "MyNewPass#9"
}
```

Response `data` (HTTP 200):

```json
{
  "reset": true
}
```

### 5.10 Reconcile obsolete customer mappings

`POST /integrations/v1/customers/reconcile`

Send up to 500 external_customer_ids. Each is answered ACTIVE | DELETED | PURGED | UNKNOWN; `obsolete` lists PURGED/UNKNOWN ids the project should drop so the customer can register afresh. customers/update also accepts has_transaction_history:true, after which Nexus refuses permanent deletion (inactivate only).

Request:

```json
{
  "project_code": "MOTHYS",
  "external_customer_ids": [
    "GSTR-1001"
  ]
}
```

Response `data` (HTTP 200):

```json
{
  "results": {
    "GSTR-1001": "PURGED"
  },
  "obsolete": [
    "GSTR-1001"
  ]
}
```

### 5.11 Validate license

`POST /integrations/v1/licenses/validate`

Identify the customer with user_id, serial_number or external_customer_id. state: ACTIVE | EXPIRED | PENDING_APPROVAL | SUSPENDED | INACTIVE.

Request:

```json
{
  "project_code": "MOTHYS",
  "user_id": "912345678"
}
```

Response `data` (HTTP 200):

```json
{
  "license_id": 12,
  "customer_id": 12,
  "license_type": "TRIAL",
  "state": "ACTIVE",
  "starts_at": "2026-11-17T09:00:00Z",
  "expires_at": "2026-12-17T09:00:00Z",
  "serial_number": "912345678",
  "user_id": "912345678",
  "valid": true,
  "active_devices": 1,
  "device_limit": 1
}
```

### 5.12 Request activation key

`POST /integrations/v1/activation/request`

Identify the customer with user_id plus EITHER the registered email OR the password (a wrong email counts as a failed attempt). Emails a one-time 9-digit key to the registered address (valid 15 minutes, 3 requests/hour). The key is never returned by the API.

Request:

```json
{
  "project_code": "MOTHYS",
  "user_id": "912345678",
  "email": "kumar@example.com"
}
```

Response `data` (HTTP 200):

```json
{
  "sent_to": "ku***@example.com",
  "expires_in_seconds": 900,
  "email_status": "accepted"
}
```

### 5.13 Verify activation key / activate device

`POST /integrations/v1/activation/verify`

Success returns a session. If another device holds the licence the answer is HTTP 409 TRANSFER_CONFIRMATION_REQUIRED with a transfer_token; call devices/transfer/confirm next.

Request:

```json
{
  "project_code": "MOTHYS",
  "user_id": "912345678",
  "email": "kumar@example.com",
  "activation_key": "123456789",
  "device_id": "PC-A1B2",
  "device_name": "Office PC"
}
```

Response `data` (HTTP 200):

```json
{
  "session_token": "nxt_example_session_token",
  "session_id": 7,
  "device_id": "PC-A1B2",
  "license": {
    "license_id": 12,
    "customer_id": 12,
    "license_type": "TRIAL",
    "state": "ACTIVE",
    "starts_at": "2026-11-17T09:00:00Z",
    "expires_at": "2026-12-17T09:00:00Z",
    "serial_number": "912345678",
    "user_id": "912345678"
  },
  "authorization": "ACTIVE"
}
```

Device conflict (HTTP 409):

```json
{
  "title": "License Already Active on Another Device",
  "message": "Your previous device session will be terminated and this device will become active. Do you want to continue?",
  "actions": [
    {
      "id": "cancel",
      "label": "Cancel"
    },
    {
      "id": "confirm",
      "label": "OK – Activate This Device"
    }
  ],
  "transfer_token": "nxx_example",
  "expires_in_seconds": 600,
  "active_device_name": "Office PC"
}
```

### 5.14 Confirm or cancel device transfer

`POST /integrations/v1/devices/transfer/confirm`

confirm=true revokes the old device's sessions immediately, activates this device and returns its session token. confirm=false changes nothing. Repeating a completed confirmation returns ALREADY_TRANSFERRED (the token is only ever returned once).

Request:

```json
{
  "project_code": "MOTHYS",
  "user_id": "912345678",
  "transfer_token": "nxx_example",
  "confirm": true
}
```

Response `data` (HTTP 200):

```json
{
  "status": "TRANSFERRED",
  "transferred": true,
  "session_token": "nxt_example_session_token",
  "session_id": 8,
  "device_id": "PC-C3D4",
  "revoked_sessions": [
    7
  ],
  "license": {
    "license_id": 12,
    "customer_id": 12,
    "license_type": "TRIAL",
    "state": "ACTIVE",
    "starts_at": "2026-11-17T09:00:00Z",
    "expires_at": "2026-12-17T09:00:00Z",
    "serial_number": "912345678",
    "user_id": "912345678"
  },
  "authorization": "ACTIVE"
}
```

### 5.15 Validate active session

`POST /integrations/v1/sessions/introspect`

Call on every protected request (or cache for <= 60 s). active=false means reject: reason is revoked-by-transfer, logout, license_expired, license_suspended, customer_inactivated or unknown_session.

Request:

```json
{
  "project_code": "MOTHYS",
  "session_token": "nxt_example_session_token"
}
```

Response `data` (HTTP 200):

```json
{
  "active": true,
  "session_id": 7,
  "device_id": "PC-A1B2",
  "user_id": "912345678",
  "customer_id": 12,
  "license_state": "ACTIVE",
  "expires_at": "2026-12-17T09:00:00Z"
}
```

### 5.16 Revoke / logout session

`POST /integrations/v1/sessions/logout`

Request:

```json
{
  "project_code": "MOTHYS",
  "session_token": "nxt_example_session_token"
}
```

Response `data` (HTTP 200):

```json
{
  "revoked": true,
  "session_id": 7
}
```

### 5.17 Record application usage

`POST /integrations/v1/usage/events`

event_type: APP_OPEN | LOGIN | HEARTBEAT | LOGOUT | DEVICE_ACTIVATION | DEVICE_TRANSFER. Send session_token or user_id. event_id makes retries safe. Up to 100 events via `events`.

Request:

```json
{
  "project_code": "MOTHYS",
  "session_token": "nxt_example_session_token",
  "event_type": "HEARTBEAT",
  "event_id": "evt-0001",
  "occurred_at": "2026-11-17T09:30:00Z"
}
```

Response `data` (HTTP 200):

```json
{
  "recorded": 1,
  "duplicates": 0
}
```

### 5.18 Retrieve safe integration configuration

`GET /integrations/v1/projects/{project_code}/config`

Never includes secrets.

Response `data` (HTTP 200):

```json
{
  "project_code": "MOTHYS",
  "name": "Mothys Inventory Management",
  "status": "SETUP_PENDING",
  "serial_length": 9,
  "activation_key_length": 9,
  "device_limit": 1,
  "transfer_policy": "SELF",
  "trial_days": 30,
  "default_license_type": "TRIAL",
  "api_version": "1.0.0"
}
```

## 6. Error codes

| Code | HTTP | Meaning |
|---|---|---|
| `UNAUTHENTICATED` | 401 | Missing or wrong X-Client-Id / X-Client-Secret. |
| `INTEGRATION_DISABLED` | 403 | The integration is disabled in Nexus. |
| `PROJECT_MISMATCH` | 403 | project_code does not belong to these credentials. |
| `RATE_LIMITED` | 429 | Too many requests; retry later. |
| `INVALID_JSON` | 400 | Body is not valid JSON. |
| `VALIDATION_ERROR` | 422 | Field errors are in error.fields. |
| `IDEMPOTENCY_KEY_REUSED` | 422 | Same Idempotency-Key with a different body. |
| `CUSTOMER_ALREADY_REGISTERED` | 409 | external_customer_id already registered. |
| `DUPLICATE_EMAIL` | 409 | Email already used by another customer of the project. |
| `CUSTOMER_NOT_FOUND` | 404 | No such customer. |
| `INVALID_CREDENTIALS` | 401 | Wrong User ID or password. |
| `ACCOUNT_LOCKED` | 423 | Locked after repeated failures; see retry_after_seconds. |
| `LICENSE_NOT_ACTIVE` | 403 | Licence is pending approval, expired, suspended or the customer is inactive. |
| `ACTIVATION_KEY_INVALID` | 400 | Wrong, used or expired activation key. |
| `TRANSFER_CONFIRMATION_REQUIRED` | 409 | Licence active on another device; confirm via devices/transfer/confirm. |
| `TRANSFER_DISABLED` | 403 | Device transfer is disabled for the project. |
| `INVALID_TRANSFER_TOKEN` | 400 | Unknown, used or cancelled transfer token. |
| `TRANSFER_EXPIRED` | 410 | Transfer confirmation window (10 min) elapsed. |
| `SESSION_NOT_FOUND` | 404 | Unknown session token. |
| `USAGE_TRACKING_DISABLED` | 403 | Usage tracking is off for the project. |
| `LICENSE_STATUS_NOT_ALLOWED` | 422 | Sync cannot grant a licence. |
| `INVALID_CURRENT_PASSWORD` | 400 | change-password: wrong current password. |
| `INVALID_NEXUS_ACCOUNT` | 400 | change-password: the account cannot sign in with a password. |
| `UNAUTHORIZED` | 401 | change-password: missing or wrong API credentials. |
| `ACCOUNT_INACTIVE` | 403 | change-password: the account is inactive. |
| `USER_NOT_FOUND` | 404 | change-password: no such User ID in this project. |
| `NEXUS_OPERATION_FAILED` | 502 | change-password: unexpected failure; nothing changed. |
| `NEXUS_UNAVAILABLE` | 503 | change-password: Nexus database unavailable. |
| `REPLAY_REQUEST` | 409 | change-password: request_id or nonce already used. |
| `RATE_LIMIT_EXCEEDED` | 429 | change-password: too many attempts. |
| `EMAIL_FAILED` | 502 | The activation email could not be sent. |
| `SERIAL_EXHAUSTED` | 503 | No free serial number. |
