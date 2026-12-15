import { useEffect, useState } from 'react';
import ActivateLicenseDialog from '../../components/ActivateLicenseDialog';
import Alert from '../../components/Alert';
import Drawer from '../../components/Drawer';
import Modal from '../../components/Modal';
import { integrationsApi } from '../../api/integrations';
import { formatDate, formatDateTime } from '../../utils/date';
import { CopyIcon, EyeIcon, EyeOffIcon, PencilIcon, RefreshIcon, TrashIcon } from '../../components/Icons';
import styles from './UniverseCustomer.module.css';

const dt = (v) => (v ? formatDateTime(v) : '—');
/** History dates come as ISO timestamps or as dd/mm/yyyy text read from the GSTR2Tally audit; null = no expiry. */
const when = (v, none = '—') => (v === null ? none : !v ? '—' : /^\d{4}-\d{2}-\d{2}/.test(v) ? dt(v) : v);
const KV = ({ k, children, mono }) => <div className={styles.kv}><span>{k}</span><span className={mono ? styles.mono : ''}>{children === '' ? '—' : children ?? '—'}</span></div>;
const Badge = ({ tone = 'info', children }) => <span className={`${styles.badge} ${styles[tone]}`}>{children}</span>;
const TONE = { Approved: 'ok', Active: 'ok', Expired: 'bad', Suspended: 'bad', Cancelled: 'bad', 'Pending Activation': 'warn' };
const USAGE = { speed: 'Speed User', normal: 'Normal User', new: 'New User', one_time: 'One-Time User', not_used: 'Not used' };
const FIELDS = [['name', 'Customer Name'], ['company_name', 'Company Name'], ['email', 'Email Address'], ['contact_number', 'Contact Number'], ['gstin', 'GSTIN']];
/** Temporary password from the cryptographic RNG: 10 chars, upper + lower + digit, no look-alikes (same rule as the Universal popup). */
function genPassword() {
  const U = 'ABCDEFGHJKLMNPQRSTUVWXYZ', L = 'abcdefghijkmnpqrstuvwxyz', D = '23456789', all = U + L + D;
  const rnd = (n) => { const a = new Uint32Array(1); crypto.getRandomValues(a); return a[0] % n; };
  const out = [U[rnd(U.length)], L[rnd(L.length)], D[rnd(D.length)], ...Array.from({ length: 7 }, () => all[rnd(all.length)])];
  for (let k = out.length - 1; k > 0; k -= 1) { const j = rnd(k + 1); [out[k], out[j]] = [out[j], out[k]]; }
  return out.join('');
}

/** Popup for a GSTR2Tally customer in the UNIVERSE Customer List: the same layout, sections and actions as the Universal customer popup. */
export default function TallyslCustomerDrawer({ code, id, onClose, onChanged }) {
  const [r, setRec] = useState(null);
  const [edit, setEdit] = useState(null);       // editable copy while "Edit Customer" is active
  const [busy, setBusy] = useState('');
  const [msg, setMsg] = useState('');
  const [errors, setErrors] = useState({});
  const [resetPw, setResetPw] = useState(null); // one-time temporary password; memory only, gone on close/refresh
  const [actOpen, setActOpen] = useState(false);
  const [actError, setActError] = useState('');
  const [suspendOpen, setSuspendOpen] = useState(false);
  const [delOpen, setDelOpen] = useState(false);
  const [delError, setDelError] = useState('');
  const [toast, setToast] = useState('');
  const showToast = (t) => { setToast(t); setTimeout(() => setToast(''), 1800); };

  useEffect(() => {
    let current = true;
    integrationsApi.universeCustomer(code, 'tallysl', id).then((d) => current && setRec(d.record), (e) => current && setMsg(e.message));
    return () => { current = false; };
  }, [code, id]);

  const run = (name, fn, ok) => async () => {
    setBusy(name); setMsg(''); setErrors({});
    try { const res = await fn(); if (ok) setMsg(ok); await onChanged(); return res; } catch (e) { setMsg(e.message); setErrors(e.errors || {}); return null; } finally { setBusy(''); }
  };
  const act = (action, body = {}) => integrationsApi.universeAction(code, 'tallysl', id, action, body);
  const can = r?.can || {};

  const saveEdit = run('save', async () => {
    const body = Object.fromEntries(FIELDS.map(([k]) => [k, edit[k] || '']));
    if (edit.newPassword) body.password = edit.newPassword;
    const res = await integrationsApi.patchUniverseCustomer(code, 'tallysl', id, body);
    setRec(res.record); setEdit(null);
  }, 'Changes saved successfully.');

  const remove = async () => {
    setBusy('delete'); setDelError('');
    try { await integrationsApi.deleteUniverseCustomer(code, 'tallysl', id); setDelOpen(false); await onChanged(); onClose(); } catch (e) { setDelError(e.message); } finally { setBusy(''); }
  };

  const reg = r?.registration;
  const lic = r?.license;
  const title = !r ? 'Customer'
    : edit ? <span className={styles.hdr}><span className={styles.hdrName}>Edit Customer – {reg.name}</span></span>
      : <span className={styles.hdr}><span className={styles.hdrName}>{reg.name}</span><span className={styles.hdrSep}>·</span><span className={styles.mono}>{code}</span><span className={styles.hdrSep}>|</span><Badge tone={TONE[reg.approval_status] || 'info'}>{reg.approval_status}</Badge></span>;

  return (
    <>
      <Drawer open onClose={onClose} wide flush titleId="tallysl-customer-title" closeLabel="Close customer" title={title}>
        {!r && <p className={styles.body}>{msg || 'Loading…'}</p>}
        {r && (
          <div style={{ display: 'flex', flexDirection: 'column', height: '100%', minHeight: 0 }}>
            {/* One unified card (no tabs): Customer Information -> Tally Details -> Nexus Account & License -> Usage & Devices -> License & Activity History */}
            <div className={`${styles.body} ${styles.cardBody} ${styles.unified}`} style={{ flex: 1, overflowY: 'auto' }}>

              {/* ---- A. Customer information ---- */}
              <section className={styles.section} aria-label="Customer information">
                <h3>Customer Information</h3>
                {edit ? (
                  <div className={styles.grid}>
                    {FIELDS.map(([k, l]) => (
                      <label key={k} className={styles.field}>{l}<input value={edit[k] || ''} onChange={(e) => setEdit({ ...edit, [k]: e.target.value })} />{errors[k] && <span className={styles.err}>{[].concat(errors[k]).join(' ')}</span>}</label>
                    ))}
                    <KV k="User ID / Serial Number" mono>{r.account.user_id}</KV>
                    <KV k="Activation Key">{r.account.activation_key_status}</KV>
                    {can.reset_password && <label className={styles.field}>Set New Password (Optional)
                      <span className={styles.inline}>
                        <input type={edit.showPw ? 'text' : 'password'} value={edit.newPassword || ''} maxLength={128} autoComplete="new-password" placeholder="Leave blank to keep current" onChange={(e) => setEdit({ ...edit, newPassword: e.target.value })} />
                        <button type="button" className={styles.regenBtn} title={edit.showPw ? 'Hide Password' : 'Show Password'} aria-label={edit.showPw ? 'Hide Password' : 'Show Password'} aria-pressed={!!edit.showPw} onClick={() => setEdit({ ...edit, showPw: !edit.showPw })}>{edit.showPw ? <EyeOffIcon size={18} aria-hidden="true" /> : <EyeIcon size={18} aria-hidden="true" />}</button>
                        <button type="button" className={styles.regenBtn} title="Generate New Password" aria-label="Generate New Password" onClick={() => setEdit({ ...edit, newPassword: genPassword(), showPw: true })}><RefreshIcon size={18} aria-hidden="true" /></button>
                      </span>
                      {edit.newPassword && edit.newPassword.length < 3 ? <span className={styles.err}>At least 3 characters.</span> : errors.password && <span className={styles.err}>{[].concat(errors.password).join(' ')}</span>}
                    </label>}
                  </div>
                ) : (
                  <div className={styles.grid}>
                    <KV k="Customer Name">{reg.name}</KV><KV k="Company Name">{reg.company_name}</KV><KV k="Email Address">{reg.email}</KV>
                    <KV k="Contact Number">{reg.contact_number}</KV><KV k="GSTIN">{reg.gstin}</KV><KV k="Address">{reg.address}</KV><KV k="External Customer ID" mono>{reg.external_customer_id}</KV>
                    <KV k="Project Code" mono>{code}</KV><KV k="Registration">{dt(reg.registered_at)}{reg.source ? ` · ${reg.source}` : ''}</KV>
                    <KV k="Approval Status"><Badge tone={TONE[reg.approval_status] || 'info'}>{reg.approval_status}</Badge></KV>
                    <KV k="Approved">{reg.approved_by ? `${reg.approved_by} · ${dt(reg.approved_at)}` : '—'}</KV>
                  </div>
                )}
              </section>

              {/* ---- B. Tally ---- */}
              <section className={styles.section} aria-label="Tally license information">
                <h3>Tally Details<Badge tone={r.tally.verified ? 'ok' : 'bad'}>{r.tally.verified ? 'Verified' : 'Verification required'}</Badge></h3>
                {!r.tally.verified && (
                  <div className={styles.alert} role="alert">
                    <b>{r.tally.title}</b>
                    {r.tally.message}
                  </div>
                )}
                <div className={styles.grid} style={{ marginTop: 8 }}>
                  <KV k="Tally Serial Number" mono>{r.tally.serial}</KV><KV k="Tally Edition">{r.tally.edition}</KV><KV k="Tally Software Services (TSS)">{r.tally.tss_details || 'Not Available'}</KV>
                  <KV k="License Administrator">{r.tally.license_admin}</KV><KV k="TSS Expiry">{r.tally.tss_expiry ? formatDate(r.tally.tss_expiry) : 'Not Available'}</KV><KV k="Virtual User Limit">{r.tally.virtual_user_limit}</KV>
                  <KV k="Company">{r.tally.company_name}</KV><KV k="GSTIN">{r.tally.gstin}</KV><KV k="Gateway Server">{r.tally.gateway_server}</KV>{r.tally.verified_at && <KV k="Verified on">{dt(r.tally.verified_at)}</KV>}
                </div>
              </section>

              {/* ---- C. Nexus account & licence ---- */}
              <section className={styles.section} aria-label="Nexus account and license">
                <h3>Nexus Account &amp; License{lic && <Badge tone={TONE[lic.status_label] || 'info'}>{lic.status_label}</Badge>}</h3>
                <div className={styles.grid}>
                  <KV k="User ID / Serial Number" mono>{r.account.user_id}</KV>
                  <KV k="Account Status"><Badge tone={r.account.account_status === 'Active' ? 'ok' : 'bad'}>{r.account.account_status}</Badge>{r.account.locked ? ' (locked)' : ''}</KV>
                  <KV k="Password Setup">{r.account.password_status}</KV>
                  <KV k="Activation">{r.account.activation_key_status}</KV>
                  {lic && <>
                    <KV k="License Type">{lic.type_label}</KV>
                    <KV k="License Duration">{lic.duration_label}</KV>
                    <KV k="Start Date">{dt(lic.starts_at)}</KV><KV k="Expiry Date">{lic.expires_at ? dt(lic.expires_at) : 'No fixed expiry'}</KV>
                    <KV k="Remaining Days">{lic.remaining_days === null ? '—' : lic.remaining_days}</KV>{lic.last_renewal_at && <KV k="Last Renewal">{dt(lic.last_renewal_at)}</KV>}
                  </>}
                </div>
                {lic?.renewal_required && <div className={styles.alert} role="alert" style={{ marginTop: 8 }}><b>License Expired — Renewal Required</b>Protected software access is denied until an authorised renewal.</div>}
                {(can.reset_password || can.set_license || can.resend || can.inactivate || can.renew || can.cancel) && (
                  <div className={styles.actMenu} role="group" aria-label="Account / License Actions">
                    <h4 className={styles.sub}>Account / License Actions</h4>
                    <div className={styles.actRow1}>
                      {can.reset_password && <span className={styles.inline}>
                        <input readOnly title="Temporary password - shown once after Reset" className={`${styles.mono} ${styles.pwOut}`} type={resetPw?.show ? 'text' : 'password'} value={resetPw?.value || ''} placeholder="Password" aria-label="Temporary password (shown once after reset)" onFocus={(e) => e.target.select()} />
                        <button type="button" className={styles.regenBtn} disabled={!!busy} title="Reset Temporary Password" aria-label="Reset Temporary Password"
                          onClick={() => window.confirm('Generate a NEW password? It is emailed to the customer, and the current password and sign-ins stop working.') && run('reset', async () => {
                            const res = await act('reset-password'); setRec(res.record); setResetPw({ value: res.result.temporary_password, show: false });
                            setMsg(res.result.email_sent ? 'The new password was emailed to the customer.' : 'The email could not be sent. Copy the password now; it is shown only here.');
                          })()}><RefreshIcon size={18} aria-hidden="true" /></button>
                        <button type="button" className={styles.iconLite} disabled={!resetPw?.value} title={resetPw?.show ? 'Hide Password' : 'Show Password'} aria-label={resetPw?.show ? 'Hide Password' : 'Show Password'} aria-pressed={!!resetPw?.show} onClick={() => setResetPw({ ...resetPw, show: !resetPw.show })}>{resetPw?.show ? <EyeOffIcon size={18} aria-hidden="true" /> : <EyeIcon size={18} aria-hidden="true" />}</button>
                        <button type="button" className={styles.iconLite} disabled={!resetPw?.value} title="Copy Password" aria-label="Copy Password" onClick={async () => { try { await navigator.clipboard.writeText(resetPw.value); showToast('Copied'); } catch { setResetPw({ ...resetPw, show: true }); showToast('Clipboard unavailable - select and press Ctrl+C'); } }}><CopyIcon size={18} aria-hidden="true" /></button>
                      </span>}
                      {can.set_license && <button type="button" className={`${styles.btn} ${styles.ghost}`} disabled={!!busy} onClick={() => { setActError(''); setActOpen(true); }}>Activate License</button>}
                      {(can.cancel || can.resend || can.inactivate || can.renew) && <>
                        <button type="button" className={styles.iconLite} aria-label="More actions" title="More actions" popoverTarget="tallysl-more-actions" onClick={(ev) => { const b = ev.currentTarget.getBoundingClientRect(); const m = document.getElementById('tallysl-more-actions'); m.style.top = `${Math.min(b.bottom + 4, window.innerHeight - 200)}px`; m.style.left = `${Math.max(8, b.right - 210)}px`; }}>⋮</button>
                        <div id="tallysl-more-actions" popover="auto" className={styles.moreMenu}>
                          {can.cancel && <button type="button" className={styles.danger} disabled={!!busy} onClick={() => window.confirm('Cancel this trial? The customer loses access.') && run('cancel', async () => { const res = await act('cancel'); setRec(res.record); }, 'Trial cancelled.')()}>Cancel Trial</button>}
                          {can.resend && <button type="button" disabled={!!busy} onClick={() => window.confirm('Resend the credentials email to this customer? A new temporary password replaces the current one.') && run('resend', async () => {
                            const res = await act('resend-setup'); setRec(res.record);
                            if (res.result.temporary_password) setResetPw({ value: res.result.temporary_password, show: true });
                            setMsg(res.result.email_sent ? 'Credentials email sent.' : 'The email could not be sent. Copy the password now; it is shown only here.');
                          })()}>Resend Credentials</button>}
                          {can.inactivate && (r.account.account_status === 'Active'
                            ? <button type="button" className={styles.danger} disabled={!!busy} onClick={() => setSuspendOpen(true)}>Inactivate</button>
                            : <button type="button" disabled={!!busy} onClick={run('react', async () => { const res = await act('reactivate'); setRec(res.record); }, 'License reactivated.')}>Reactivate</button>)}
                          {can.renew && <button type="button" disabled={!!busy} onClick={run('renew', async () => { const res = await act('renew'); setRec(res.record); }, 'License renewed.')}>Renew License</button>}
                        </div>
                      </>}
                    </div>
                  </div>
                )}
              </section>

              {/* ---- D. Usage & devices ---- */}
              <section className={styles.section} aria-label="Usage and devices">
                <h3>Usage &amp; Devices<span className={styles.badges}><Badge tone="info">{USAGE[r.usage.category] || '—'}</Badge><Badge tone={r.devices.active_session ? 'ok' : 'warn'}>{r.devices.active_session ? 'Active session' : 'No active session'}</Badge></span></h3>
                <div className={styles.grid}>
                  <KV k="Last Login">{dt(r.usage.last_login)}</KV><KV k="Last Used">{dt(r.usage.last_used)}</KV><KV k="Total Logins">{r.usage.total_logins}</KV>
                  <KV k="Active Days">{r.usage.active_days}</KV><KV k="Software Opens">{r.usage.total_opens}</KV>
                  <KV k="Today / This Month">{r.usage.duration_available ? `${r.usage.daily_minutes ?? 0} min / ${r.usage.monthly_minutes} min` : 'Data Unavailable'}</KV>
                  <KV k="Authorized Device">{r.devices.current || 'No device authorized yet.'}</KV>
                  <KV k="Device Status">{r.devices.active_session ? 'Active session' : r.devices.current ? 'No active session' : 'Not authorized'}</KV>
                  <KV k="Last Seen">{dt(r.devices.last_seen_at)}</KV><KV k="Last Device Transfer">{dt(r.devices.last_transfer_at)}</KV>
                  <KV k="App Version">{r.devices.app_version}</KV>
                </div>
                {r.usage.note && <p className={styles.muted} style={{ marginTop: 6 }}>{r.usage.note}</p>}
                <div className={styles.tableWrap}><table className={styles.table}><thead><tr><th>Device</th><th>Status</th><th>Authorized</th><th>Ended</th><th>Reason</th></tr></thead>
                  <tbody>{r.devices.history.map((d, i) => <tr key={i}><td>{d.device}</td><td>{d.status}</td><td>{dt(d.authorized_at)}</td><td>{dt(d.ended_at)}</td><td>{d.reason || '—'}</td></tr>)}
                    {r.devices.history.length === 0 && <tr><td colSpan={5}>No device authorized yet.</td></tr>}</tbody></table></div>
              </section>

              {/* ---- E. License & activity history (read-only) ---- */}
              <section className={styles.section} aria-label="License and activity history">
                <h3>License &amp; Activity History</h3>
                <h4 className={styles.sub}>License Changes, Renewals &amp; Extensions</h4>
                <div className={`${styles.tableWrap} ${styles.scroll5}`}><table className={styles.table}><thead><tr><th>When</th><th>Action</th><th>Type</th><th>Years</th><th>From</th><th>To</th><th>By</th></tr></thead>
                  <tbody>{r.history.terms.map((t, i) => <tr key={i}><td>{dt(t.at)}</td><td>{t.action}</td><td>{t.type}</td><td>{t.years || '—'}</td><td>{when(t.from)}</td><td>{when(t.to, 'No expiry')}</td><td>{t.by || '—'}</td></tr>)}
                    {r.history.terms.length === 0 && <tr><td colSpan={7}>No changes recorded.</td></tr>}</tbody></table></div>
                <h4 className={styles.sub}>Approval, Activation &amp; Device Transfer Audit</h4>
                <div className={`${styles.tableWrap} ${styles.scroll5}`}><table className={styles.table}><thead><tr><th>When</th><th>Event</th><th>Result</th><th>Detail</th><th>By</th></tr></thead>
                  <tbody>{r.history.audit.map((a, i) => <tr key={i}><td>{dt(a.at)}</td><td>{a.action}</td><td>{a.ok ? 'OK' : 'Failed'}</td><td>{a.detail || '—'}</td><td>{a.by || '—'}</td></tr>)}
                    {r.history.audit.length === 0 && <tr><td colSpan={5}>No events recorded.</td></tr>}</tbody></table></div>
              </section>
              {msg && <p role="status" className={styles.muted}>{msg}</p>}
            </div>

            {/* ---- Customer card actions (bottom-right) ---- */}
            {!edit && (can.edit || can.delete) && (
              <div className={styles.cardActions}>
                {can.edit && <button type="button" className={styles.iconAct} title="Edit Customer" aria-label="Edit Customer" disabled={!!busy}
                  onClick={() => { setErrors({}); setMsg(''); setEdit({ ...reg }); }}><PencilIcon size={18} aria-hidden="true" /></button>}
                {can.delete && <button type="button" className={`${styles.iconAct} ${styles.iconDanger}`} title="Delete Customer" aria-label="Delete Customer" disabled={!!busy}
                  onClick={() => { setDelError(''); setDelOpen(true); }}><TrashIcon size={18} aria-hidden="true" /></button>}
              </div>
            )}
            {edit && (
              <div className={styles.footer}><span className={styles.grow}>Editing — nothing is saved until you press Save Changes.</span>
                <button type="button" className={`${styles.btn} ${styles.ghost}`} onClick={() => { setEdit(null); setErrors({}); }}>Cancel</button>
                <button type="button" className={styles.btn} disabled={busy === 'save' || (edit.newPassword && edit.newPassword.length < 3)} onClick={saveEdit}>{busy === 'save' ? 'Saving…' : 'Save Changes'}</button></div>
            )}
          </div>
        )}
      </Drawer>
      {toast && <div role="status" aria-live="polite" className={styles.toast}>{toast}</div>}
      {actOpen && r && (
        <ActivateLicenseDialog customer={{ name: reg.name, email: reg.email, serial: r.account.user_id }}
          extending={lic?.type_label === 'Trial' && lic.status === 'ACTIVE'} currentExpiry={lic?.expires_at}
          initialPaid={Boolean(lic?.paid)} busy={busy === 'activate'} error={actError} onClose={() => { setActOpen(false); setActError(''); }}
          onSave={async (v) => {
            setBusy('activate'); setActError('');
            try {
              const res = v.extending ? await act('extend-trial', { days: v.days })
                : await act('activate', { license_plan: v.plan, paid: v.paid, trial_days: v.days, years: v.years, custom_days: v.customDays });
              setRec(res.record); setActOpen(false); setMsg('License activated. The customer keeps the same User ID and password.'); await onChanged();
            } catch (e) { setActError(e.message); } finally { setBusy(''); }
          }} />
      )}
      {suspendOpen && (
        <Modal title="Suspend Customer License" onClose={busy === 'sus' ? () => {} : () => setSuspendOpen(false)}>
          <p>Are you sure you want to suspend this customer&apos;s license? The customer will lose access to the software while the license is suspended. You can reactivate the license later.</p>
          <div className={styles.actions} style={{ justifyContent: 'flex-end', marginTop: 12 }}>
            <button type="button" className={`${styles.btn} ${styles.ghost}`} disabled={busy === 'sus'} onClick={() => setSuspendOpen(false)}>Cancel</button>
            <button type="button" className={`${styles.btn} ${styles.danger}`} disabled={busy === 'sus'} onClick={run('sus', async () => { const res = await act('inactivate'); setRec(res.record); setSuspendOpen(false); }, 'License suspended.')}>{busy === 'sus' ? 'Suspending…' : 'Confirm Suspension'}</button>
          </div>
        </Modal>
      )}
      {delOpen && (
        <Modal title="Delete Customer" onClose={busy === 'delete' ? () => {} : () => setDelOpen(false)}>
          <p>Permanently delete <strong>{reg?.name}</strong> ({r?.account?.user_id})? The licence, devices and usage history are removed and the Tally Serial can register again. This cannot be undone.</p>
          {delError && <Alert type="error">{delError}</Alert>}
          <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
            <button type="button" className={`${styles.btn} ${styles.ghost}`} disabled={busy === 'delete'} onClick={() => setDelOpen(false)}>Cancel</button>
            <button type="button" className={`${styles.btn} ${styles.danger}`} disabled={busy === 'delete'} onClick={remove}>{busy === 'delete' ? 'Deleting…' : 'Delete Customer'}</button>
          </div>
        </Modal>
      )}
    </>
  );
}
