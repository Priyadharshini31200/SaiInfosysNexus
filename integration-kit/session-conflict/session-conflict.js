/**
 * Nexus session conflict confirmation, v1. One popup and one behaviour for every Nexus-integrated web application.
 * No dependencies and no framework: copy this file into the application and import it. See README.md.
 *
 * It only asks the question and sends the customer's answer back through functions the application supplies.
 * Authentication, device transfer and session termination stay in Nexus and the application's backend.
 */
export const VERSION = '1.0.0';
export const TITLE = 'Session Already Active';
export const MESSAGE = 'Another system is already active. Do you want to terminate the previous session and continue?';

/**
 * Recognises the conflict answers Nexus gives; returns null for anything else.
 *   { type: 'token', transferToken }  activation/verify (e.g. Mothys): answer through devices/transfer/confirm
 *   { type: 'flag' }                  devices/authorize (UNIVERSE): repeat the call with confirm_transfer true / false
 *   { type: 'tally' }                 Tally SL login / activate: repeat with confirm_transfer true; Cancel sends nothing
 * `body` may be the Nexus response as received, or passed on by the application's backend (also under FastAPI's `detail`).
 */
export function findConflict(body) {
  for (const part of [body?.error, body?.detail?.error, body?.detail, body]) {
    if (part?.code === 'TRANSFER_CONFIRMATION_REQUIRED') {
      return part.transfer_token ? { type: 'token', transferToken: part.transfer_token } : { type: 'flag' };
    }
    if (part?.code === 'device_conflict' || part?.code === 'confirmation_required') return { type: 'tally' };
  }
  return null;
}

const css = {
  overlay: 'position:fixed;inset:0;z-index:2147483647;display:flex;align-items:center;justify-content:center;padding:16px;background:rgba(10,25,47,.55);font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif',
  box: 'box-sizing:border-box;width:100%;max-width:400px;padding:20px 22px 16px;border-radius:10px;background:#fff;box-shadow:0 18px 48px rgba(10,25,47,.28);text-align:left',
  title: 'margin:0 0 8px;font-size:16px;font-weight:600;line-height:1.35;color:#12305a',
  text: 'margin:0;font-size:14px;line-height:1.5;color:#3d4b60',
  actions: 'display:flex;justify-content:flex-end;gap:8px;margin-top:18px',
  button: 'box-sizing:border-box;min-width:84px;height:34px;margin:0;padding:0 16px;border-radius:6px;font-family:inherit;font-size:13px;font-weight:600;line-height:1;cursor:pointer',
  cancel: 'border:1px solid #c9d2e0;background:#fff;color:#12305a',
  ok: 'border:1px solid #12305a;background:#12305a;color:#fff',
};

let open = null; // one popup at a time: a second request while it is showing gets the same answer

/** Shows the popup. Resolves true for OK, false for Cancel or Escape. Cancel has the initial focus. */
export function confirmSessionConflict({ document: doc = globalThis.document } = {}) {
  if (open) return open;
  open = new Promise((resolve) => {
    const before = doc.activeElement;
    const make = (tag, style, text) => {
      const node = doc.createElement(tag);
      node.style.cssText = style;
      if (text) node.textContent = text;
      return node;
    };
    const overlay = make('div', css.overlay);
    const box = make('div', css.box);
    box.setAttribute('role', 'alertdialog');
    box.setAttribute('aria-modal', 'true');
    box.setAttribute('aria-labelledby', 'nexus-session-conflict-title');
    box.setAttribute('aria-describedby', 'nexus-session-conflict-text');
    const title = make('h2', css.title, TITLE);
    title.id = 'nexus-session-conflict-title';
    const text = make('p', css.text, MESSAGE);
    text.id = 'nexus-session-conflict-text';
    const actions = make('div', css.actions);
    const cancel = make('button', `${css.button};${css.cancel}`, 'Cancel');
    const ok = make('button', `${css.button};${css.ok}`, 'OK');
    cancel.type = 'button';
    ok.type = 'button';

    const close = (answer) => {
      doc.removeEventListener('keydown', onKey, true);
      overlay.remove();
      open = null;
      before?.focus?.();
      resolve(answer);
    };
    const onKey = (event) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        close(false);
      } else if (event.key === 'Tab') { // keep the keyboard inside the popup
        event.preventDefault();
        (doc.activeElement === cancel ? ok : cancel).focus();
      }
    };
    cancel.addEventListener('click', () => close(false));
    ok.addEventListener('click', () => close(true));
    doc.addEventListener('keydown', onKey, true);

    actions.append(cancel, ok);
    box.append(title, text, actions);
    overlay.append(box);
    doc.body.append(overlay);
    cancel.focus();
  });
  return open;
}

/**
 * Runs a sign-in / activation request and, on a conflict, asks the customer and sends the answer.
 *   send(extra)                        calls the application's endpoint with `extra` merged into its body; resolves with the parsed JSON
 *                                      (also for HTTP 409 - do not throw it away)
 *   confirmTransfer({ transfer_token, confirm })
 *                                      needed for 'token' conflicts only: calls devices/transfer/confirm through the backend
 * Resolves { conflict: false, body }                the request went through (or failed for another reason): handle `body` as usual
 *          { conflict: true, confirmed: false }     Cancel: the previous session stays active; do not sign this one in
 *          { conflict: true, confirmed: true, body } OK: `body` is the answer to the confirmation - still check it for errors
 */
export async function resolveSessionConflict({ send, confirmTransfer, confirm = confirmSessionConflict }) {
  const first = await send({});
  const found = findConflict(first);
  if (!found) return { conflict: false, body: first };
  if (found.type === 'token' && !confirmTransfer) throw new Error('This conflict has a transfer_token: pass confirmTransfer.');
  const confirmed = await confirm();
  let body;
  if (found.type === 'token') body = await confirmTransfer({ transfer_token: found.transferToken, confirm: confirmed });
  else if (found.type === 'flag') body = await send({ confirm_transfer: confirmed });
  else if (confirmed) body = await send({ confirm_transfer: true });
  return { conflict: true, confirmed, body };
}
