# Universal vs legacy feature parity (GSTR2Tally -> GSTR001)

| Feature | Universal status |
|---|---|
| Customer create / view / edit / search | Done (existing) |
| Soft delete (revoke access, keep audit) | Done, d91b8e6 (migration 0011 pending in prod) |
| Inactivate / Reactivate | Done |
| Trial extend / cancel / expire / renew | Done (cancel+expire buttons added) |
| Paid activation popup (plans, confirm) | Done (existing Activate License dialog) |
| Reset password / resend credentials (admin) | Done |
| API: register, auth/verify, change-password, licenses/validate, activation, device authorize/transfer, sessions introspect/logout, usage | Done (existing) |
| API: auth/forgot-password, auth/reset-password | Added - UNVERIFIED (no test run) |
| GSTR2Tally rows still shown read-only until `migrate_tallysl_to_universal` is run | OPEN |
| Postman collection | OPEN |
| Remove legacy module | NOT DONE (by design) |

## New endpoints (POST, X-Client-Id / X-Client-Secret, body includes project_code)
- `auth/forgot-password` `{user_id, email}` -> `{sent:true, expires_in_seconds:900}` (same reply for unknown users; 9-digit code emailed)
- `auth/reset-password` `{user_id, reset_code, new_password}` -> `{reset:true}`; errors: 400 `RESET_CODE_INVALID`, 422 `VALIDATION_ERROR`. Revokes all sessions.
