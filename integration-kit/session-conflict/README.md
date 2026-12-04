# Nexus Session Conflict Confirmation (v1.0.0)

The standard for every application integrated with Sai Infosys Nexus. Nexus cannot draw a popup inside another application: **each client application must add this to its own sign-in / activation screen.**

## The popup

| Item | Standard |
|---|---|
| Title | Session Already Active |
| Message | Another system is already active. Do you want to terminate the previous session and continue? |
| Buttons | **Cancel**, then **OK**, aligned right, equal height |
| Default focus | Cancel. Escape means Cancel |
| Cancel | The previous session stays active. The new system is not signed in |
| OK | The previous session is terminated and the new system continues |

Show this wording instead of the `title` / `message` text in the API response.

## Conflict answers (existing Nexus APIs, unchanged)

| Application type | Request | HTTP 409 code | OK | Cancel |
|---|---|---|---|---|
| Connected project with activation keys (e.g. Mothys) | `activation/verify` | `TRANSFER_CONFIRMATION_REQUIRED` with `transfer_token` | `devices/transfer/confirm` with `confirm: true` | the same call with `confirm: false` |
| UNIVERSE project | `devices/authorize` | `TRANSFER_CONFIRMATION_REQUIRED` | repeat with `confirm_transfer: true` | repeat with `confirm_transfer: false` |
| Tally SL (GSTR2Tally) | login / `activate/confirm/` | `device_conflict` or `confirmation_required` | repeat with `confirm_transfer: true` | send nothing |

`TRANSFER_DISABLED` is a refusal, not a question: show it as an error.

## Web applications (React, Vue, plain JavaScript, Electron)

Copy `session-conflict.js` into the application.

```js
import { resolveSessionConflict } from './session-conflict';

const post = (url, body) => fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
  .then((r) => r.json());   // keep the body of a 409

const result = await resolveSessionConflict({
  send: (extra) => post('/api/auth/activate', { ...form, ...extra }),
  confirmTransfer: (answer) => post('/api/auth/transfer-confirm', { user_id: form.user_id, ...answer }), // activation-key projects only
});
if (result.conflict && !result.confirmed) return;   // Cancel: stay on this screen
finishSignIn(result.body);                          // check it for errors as usual
```

Your HTTP client must hand the 409 body to `send`'s caller. With axios, catch the error and return `error.response.data`.

## What the application's backend must do

The browser never calls Nexus directly (the API secret stays on the server). The backend must:

1. Pass the Nexus 409 `error.code` and, when present, `transfer_token` to its own frontend, unchanged.
2. Forward `confirm_transfer` to Nexus (UNIVERSE and Tally SL).
3. Activation-key projects: provide a route that calls `devices/transfer/confirm` with `user_id`, `transfer_token`, `confirm`.
4. Keep enforcing sessions as before (`sessions/introspect`). The popup is not a security control.

## Desktop applications that are not web based (.NET, Python, other EXE)

The script does not run there. Build the same dialog natively with the title, message, button order, default and behaviour above, using the API calls in the table.

## Adoption checklist

- [ ] Wording and buttons match this page
- [ ] Cancel: previous system still works, new system is not signed in
- [ ] OK: previous system is signed out at its next check, new system works
- [ ] Escape and keyboard focus behave as Cancel-first
- [ ] `TRANSFER_DISABLED` and licence errors show as errors, with no popup

## Tests

`node --test integration-kit/session-conflict/session-conflict.test.mjs`
