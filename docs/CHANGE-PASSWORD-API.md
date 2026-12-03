# Nexus Universal: Change Password API

For the backends of Mothys Inventory, GSTR2Tally (GSTR001) and every later Universal project. Call it from your **backend only**, never from a browser or desktop client.

`POST /api/integrations/v1/auth/change-password` (prefix your Nexus base URL, for example `https://<host>/nexus`)

## 1. Authentication

| Layer | Requirement |
|---|---|
| Transport | HTTPS |
| Project | `X-Client-Id` and `X-Client-Secret` headers (the same credentials as the other `/integrations/v1/` calls) |
| Body | AES-256-GCM envelope with your project's key |

No separate HMAC signature is used: the GCM tag authenticates the body and the metadata.

**Encryption is mandatory in production** (`DJANGO_DEBUG=False`); plaintext requests are refused (422). The only exception is a temporary migration list on the Nexus side, `INTEGRATION_PLAINTEXT_PASSWORD_PROJECTS`, for a project that has no key yet. A project with a key is always encrypted-only. Each accepted plaintext request is logged.

## 2. Request envelope (version "1")

```json
{
  "version": "1",
  "kid": "mothys-key-v1",
  "nonce": "<base64, 12 random bytes>",
  "ciphertext": "<base64>",
  "tag": "<base64, 16 bytes>",
  "timestamp": 1796292000,
  "request_id": "0f6f1c1e-5b0a-4c55-9d0e-2f6f3f0a9b11"
}
```

- Exactly these seven fields. `timestamp` is an integer (unix seconds), accepted within 300 seconds of Nexus time. Keep your clock synchronised.
- `request_id` is a new lower-case UUID and `nonce` is new random bytes **for every attempt, including retries**.
- Maximum body size: 8192 bytes.

Encrypted payload (UTF-8 JSON):

```json
{"project_code": "MOTHYS", "user_id": "735149529", "current_password": "CurrentPassword123", "new_password": "NewPassword456"}
```

Associated data (UTF-8, not sent; both sides build it):

```
request:  nexus.cpw|1|req|{project_code}|{client_id}|{kid}|{timestamp}|{request_id}
response: nexus.cpw|1|res|{project_code}|{client_id}|{kid}|{timestamp}|{request_id}|{http_status}
```

## 3. Response

Once Nexus has authenticated your envelope, the answer (success or error) is an envelope with the same seven fields. It echoes your `kid` and `request_id`; `nonce` and `timestamp` are new.

Decrypted success (HTTP 200):

```json
{"ok": true, "success": true, "code": "PASSWORD_CHANGED", "message": "Password changed successfully",
 "data": {"changed": true, "sessions_revoked": 1, "login_required": true}, "request_id": "<nexus id>"}
```

Decrypted error:

```json
{"ok": false, "success": false, "code": "INVALID_CURRENT_PASSWORD", "message": "The current password is incorrect.",
 "error": {"code": "INVALID_CURRENT_PASSWORD", "message": "The current password is incorrect."}, "request_id": "<nexus id>"}
```

Errors raised **before** authentication (bad credentials, bad envelope, stale timestamp, unknown key, failed tag) are plain JSON in the same shape.

**Show success only if** the response decrypts, the echoed `request_id` is yours, and the decrypted `code` is `PASSWORD_CHANGED`. A plaintext or undecryptable answer to an encrypted request is a failure.

| HTTP | code | Meaning |
|---|---|---|
| 400 | `INVALID_CURRENT_PASSWORD` | Wrong current password (counts towards the lock-out) |
| 400 | `INVALID_NEXUS_ACCOUNT` | The account cannot sign in with a password |
| 401 | `UNAUTHORIZED` | Credentials, HTTPS, key, tag or timestamp rejected. The reason is only in the Nexus audit log |
| 403 | `ACCOUNT_INACTIVE` | Account is inactive |
| 403 | `PROJECT_MISMATCH` / `INTEGRATION_DISABLED` | Wrong `project_code`, or the integration is switched off |
| 404 | `USER_NOT_FOUND` | No such User ID in your project |
| 409 | `REPLAY_REQUEST` | `request_id` or `nonce` already used |
| 422 | `VALIDATION_ERROR` | Bad input; new password under 8 characters or equal to the current one; plaintext where encryption is required |
| 423 | `ACCOUNT_LOCKED` | 5 wrong passwords; locked 15 minutes |
| 429 | `RATE_LIMIT_EXCEEDED` | Over 10 attempts per account in 15 minutes, or the project request limit |
| 502 | `NEXUS_OPERATION_FAILED` | Unexpected failure; nothing was changed |
| 503 | `NEXUS_UNAVAILABLE` | Database unavailable |

If you receive no answer (timeout), the outcome is unknown: check with `auth/verify` using the new password before retrying.

## 4. Reference client (Python)

```python
import base64, json, os, time, uuid, requests
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

def change_password(base, client_id, secret, project, kid, key_b64, user_id, current, new):
    key, b64 = base64.b64decode(key_b64), lambda b: base64.b64encode(b).decode()
    ts, rid, nonce = int(time.time()), str(uuid.uuid4()), os.urandom(12)
    payload = {"project_code": project, "user_id": user_id, "current_password": current, "new_password": new}
    aad = f"nexus.cpw|1|req|{project}|{client_id}|{kid}|{ts}|{rid}".encode()
    sealed = AESGCM(key).encrypt(nonce, json.dumps(payload).encode(), aad)
    r = requests.post(f"{base}/api/integrations/v1/auth/change-password", timeout=20, allow_redirects=False,
                      headers={"X-Client-Id": client_id, "X-Client-Secret": secret},
                      json={"version": "1", "kid": kid, "nonce": b64(nonce), "ciphertext": b64(sealed[:-16]),
                            "tag": b64(sealed[-16:]), "timestamp": ts, "request_id": rid})
    e = r.json()
    if "ciphertext" not in e:                      # refused before authentication: always a failure
        return False, e.get("code")
    if e["request_id"] != rid or e["kid"] != kid or abs(time.time() - e["timestamp"]) > 300:
        return False, "BAD_RESPONSE"
    aad = f"nexus.cpw|1|res|{project}|{client_id}|{kid}|{e['timestamp']}|{rid}|{r.status_code}".encode()
    body = json.loads(AESGCM(key).decrypt(base64.b64decode(e["nonce"]),
                      base64.b64decode(e["ciphertext"]) + base64.b64decode(e["tag"]), aad))
    return r.status_code == 200 and body["code"] == "PASSWORD_CHANGED", body["code"]
```

## 5. Keys

Generate one key per project, on the server:

```bash
python -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"
```

In the Nexus environment (`.env` or secret manager, file mode 600, never in Git):

```
INTEGRATION_ENCRYPTION_KEYS='{"MOTHYS":{"mothys-key-v1":"<key A>"},"GSTR001":{"gstr001-key-v1":"<key B>"}}'
```

Give each project only its own key and `kid`, over a secure channel. Never share a key between projects.

**Rotation:** add `mothys-key-v2` beside `v1` and restart Nexus; switch the project to `v2`; then remove `v1` and restart. If a key leaks, remove it immediately. Removing a project's last key does not re-open plaintext in production: the project is refused until it has a key again.

## 6. What changes in Nexus

- Only that account's password hash is updated (plus `must_change_password` is cleared). User ID, licence, subscription and activation are untouched.
- All active sessions (`nxt_` tokens) of that account are revoked; `sessions/introspect` answers `active: false`, reason `password_changed`. Pending device transfers and unused reset codes stop working. The user signs in again. Nexus Universal has no refresh tokens.
- A User ID belongs to exactly one project. Two projects that hold the same e-mail address have **separate** accounts and passwords; changing one does not change the other.
- Only Universal accounts are covered. Records that exist solely in the older GSTR2Tally registry answer `USER_NOT_FOUND`.

## 7. What each project must do (Mothys, GSTR2Tally)

1. Add a backend route that receives the user's current and new password over HTTPS and calls this API.
2. Store the client secret and the encryption key in server environment variables.
3. Remove any local password store or cached password; verify sign-in with `auth/verify` or `devices/authorize`.
4. On success, end your own local session for that user and ask them to sign in again.
5. Never log passwords, keys or decrypted payloads.

## 8. Deployment and rollback (Nexus)

No migration and no new package (`cryptography` is already in `requirements.txt`).

1. Note the current commit (`git rev-parse HEAD`) for rollback.
2. **Before restarting**, give each calling project a key. A project that still sends plaintext must be named in `INTEGRATION_PLAINTEXT_PASSWORD_PROJECTS` (for example `MOTHYS`), otherwise its password changes are refused from the restart on.
3. Confirm HTTPS detection: behind Nginx, `DJANGO_BEHIND_PROXY=True` and `proxy_set_header X-Forwarded-Proto $scheme;`. HTTPS is always required when `DJANGO_DEBUG=False`. Nginx must set the header itself (never pass the client's value), including in the `/nexus/api/` location, and the Django port must listen on `127.0.0.1` only. Check on the server with `sudo nginx -T | grep -nE 'location|proxy_pass|X-Forwarded-Proto'`.
4. Restart **only the Nexus service**. No Nginx change and no other service restart is needed if step 3 is already in place.
5. Migrate listed projects one at a time: ready the project's client, add its key, remove it from the list, restart Nexus.
6. When the list is empty, delete the setting.

Rollback: to return one project to plaintext, remove its key **and** add it to the list; or check out the previous commit and restart the Nexus service. No database rollback is needed.
