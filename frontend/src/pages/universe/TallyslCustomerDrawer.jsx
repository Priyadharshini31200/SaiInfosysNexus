import { useEffect, useState } from 'react';
import ActivateLicenseDialog from '../../components/ActivateLicenseDialog';
import Drawer from '../../components/Drawer';
import Modal from '../../components/Modal';
import { integrationsApi } from '../../api/integrations';
import { formatDateTime } from '../../utils/date';
import { CopyIcon, EyeIcon, EyeOffIcon, PencilIcon, RefreshIcon, TrashIcon } from '../../components/Icons';
import styles from './UniverseCustomer.module.css';

const dt = (v) => (v ? formatDateTime(v) : '—');
const KV = ({ k, children, mono }) => <div className={styles.kv}><span>{k}</span><span className={mono ? styles.mono : ''}>{children || '—'}</span></div>;
const Badge = ({ tone, children }) => <span className={`${styles.badge} ${styles[tone]}`}>{children}</span>;
const FIELDS = [['name', 'Customer Name'], ['company_name', 'Company Name'], ['email', 'Email'], ['contact_number', 'Contact Number'], ['gstin', 'GSTIN']];
const Section = ({ title, badge, children }) => <section className={styles.section} aria-label={title}><h3>{title}{badge}</h3><div className={styles.grid}>{children}</div></section>;

/** Same words and colours as the Customer List row. */
function statusOf(lic) {
  if (!lic) return ['Pending Approval', 'warn'];
  if (lic.status === 'TRIAL_CANCELLED') return ['Cancelled', 'bad'];
  if (lic.status === 'INACTIVE') return ['Suspended', 'bad'];
  if (lic.status === 'PENDING') return ['Pending Activation', 'warn'];
  if (lic.expires_at && new Date(lic.expires_at) <= new Date()) return ['Expired', 'bad'];
  return ['Active', 'ok'];
}

/** Popup for a GSTR2Tally customer shown in the Customer List, laid out like the Universal customer popup. */
export default function TallyslCustomerDrawer({ code, id, onClose, onChanged }) {
  const [r, setRec] = useState(null);
  const [error, setError] = useState('');
  const [edit, setEdit] = useState(null); // editable copy while editing
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [activate, setActivate] = useState(false);
  const [pw, setPw] = useState(null); // one-time temporary password from Reset; memory only
  const [msg, setMsg] = useState('');
  useEffect(() => {
    let current = true;
    integrationsApi.universeCustomer(code, 'tallysl', id).then((d) => current && setRec(d.record), (e) => current && setError(e.message));
    return () => { current = false; };
  }, [code, id]);

  const run = async (fn) => {
    setBusy(true); setError('');
    try { await fn(); } catch (e) { setError([e.message, ...Object.entries(e.errors || {}).map(([k, v]) => `${k}: ${[].concat(v).join(' ')}`)].join(' ')); } finally { setBusy(false); }
  };
  const save = () => run(async () => {
    const body = Object.fromEntries(FIELDS.map(([k]) => [k, edit[k] || '']));
    const { record } = await integrationsApi.patchUniverseCustomer(code, 'tallysl', id, body);
    setRec(record); setEdit(null); await onChanged();
  });
  const remove = () => run(async () => {
    await integrationsApi.deleteUniverseCustomer(code, 'tallysl', id);
    await onChanged(); onClose();
  });

  const act = (action, body) => integrationsApi.universeAction(code, 'tallysl', id, action, body);
  const saveLicense = (v) => run(async () => {
    const { record } = v.extending ? await act('extend-trial', { days: v.days })
      : await act('activate', { license_plan: v.plan, paid: v.paid, trial_days: v.days, years: v.years, custom_days: v.customDays });
    setRec(record); setActivate(false); setMsg('License activated. The customer keeps the same User ID and password.'); await onChanged();
  });
  const resetPassword = () => window.confirm('Generate a NEW password? It is emailed to the customer, and the current password and sign-ins stop working.') && run(async () => {
    const { record, result } = await act('reset-password');
    setRec(record); setPw({ value: result.temporary_password, show: false });
    setMsg(result.email_sent ? 'The new password was emailed to the customer.' : 'The email could not be sent. Copy the password now; it is shown only here.');
  });
  const copy = async () => { try { await navigator.clipboard.writeText(pw.value); setMsg('Copied.'); } catch { setPw({ ...pw, show: true }); setMsg('Clipboard unavailable - select the password and press Ctrl+C.'); } };
  const [status, tone] = statusOf(r?.license);
  const title = r
    ? <span className={styles.hdr}><span className={styles.hdrName}>{edit ? `Edit Customer – ${r.name}` : r.name}</span><span className={styles.hdrSep}>·</span><span className={styles.mono}>{code}</span><span className={styles.hdrSep}>|</span><Badge tone={tone}>{status}</Badge></span>
    : 'Customer';

  return (
    <Drawer open onClose={onClose} wide flush titleId="tallysl-customer-title" closeLabel="Close customer" title={title}>
      {!r && <p className={styles.body}>{error || 'Loading…'}</p>}
      {r && (
        <div style={{ display: 'flex', flexDirection: 'column', height: '100%', minHeight: 0 }}>
          <div className={`${styles.body} ${styles.cardBody} ${styles.unified}`} style={{ flex: 1, overflowY: 'auto' }}>
            {error && !confirm && !activate && <p role="alert" className={styles.err}>{error}</p>}
            <Section title="Customer Information">
              {edit ? FIELDS.map(([k, l]) => <label key={k} className={styles.field}>{l}<input value={edit[k] || ''} onChange={(e) => setEdit({ ...edit, [k]: e.target.value })} /></label>) : <>
                <KV k="Customer Name">{r.name}</KV><KV k="Company Name">{r.company_name}</KV><KV k="Email Address">{r.email}</KV>
                <KV k="Contact Number">{r.contact_number}</KV><KV k="GSTIN">{r.gstin}</KV><KV k="Project Code" mono>{code}</KV>
                <KV k="Registration">{`${dt(r.registered_at)} · GSTR2Tally`}</KV>
              </>}
            </Section>
            <Section title="Tally Details">
              <KV k="Tally Serial Number" mono>{r.tally_serial}</KV><KV k="Tally Edition">{r.tally?.edition}</KV><KV k="TSS Expiry">{r.tally?.tss_expiry_date}</KV>
              <KV k="License Administrator">{r.tally?.license_administrator}</KV><KV k="Gateway Server">{r.tally?.gateway_server}</KV>
            </Section>
            <Section title="Nexus Account & License" badge={<Badge tone={tone}>{status}</Badge>}>
              <KV k="User ID / Serial Number" mono>{r.tally_serial}</KV><KV k="License Type">{r.license?.type}</KV>
              <KV k="Start Date">{dt(r.license?.activated_at)}</KV><KV k="Expiry Date">{r.license?.expires_at ? dt(r.license.expires_at) : 'No fixed expiry'}</KV>
            </Section>
            {(r.can.activate || r.can.reset_password) && (
              <div className={styles.actMenu} role="group" aria-label="Account / License Actions">
                <h4 className={styles.sub}>Account / License Actions</h4>
                <div className={styles.actRow1}>
                  {r.can.reset_password && <span className={styles.inline}>
                    <input readOnly className={`${styles.mono} ${styles.pwOut}`} type={pw?.show ? 'text' : 'password'} value={pw?.value || ''} placeholder="Password" aria-label="Temporary password (shown once after reset)" onFocus={(e) => e.target.select()} />
                    <button type="button" className={styles.regenBtn} disabled={busy} title="Reset Temporary Password" aria-label="Reset Temporary Password" onClick={resetPassword}><RefreshIcon size={18} aria-hidden="true" /></button>
                    <button type="button" className={styles.iconLite} disabled={!pw} title={pw?.show ? 'Hide Password' : 'Show Password'} aria-label={pw?.show ? 'Hide Password' : 'Show Password'} onClick={() => setPw({ ...pw, show: !pw.show })}>{pw?.show ? <EyeOffIcon size={18} aria-hidden="true" /> : <EyeIcon size={18} aria-hidden="true" />}</button>
                    <button type="button" className={styles.iconLite} disabled={!pw} title="Copy Password" aria-label="Copy Password" onClick={copy}><CopyIcon size={18} aria-hidden="true" /></button>
                  </span>}
                  {r.can.activate && <button type="button" className={`${styles.btn} ${styles.ghost}`} disabled={busy} onClick={() => { setError(''); setMsg(''); setActivate(true); }}>Activate License</button>}
                </div>
              </div>
            )}
            {msg && <p role="status" className={styles.muted}>{msg}</p>}
            <Section title="Usage & Devices">
              <KV k="Authorized Device">{r.device?.name || 'No device authorized yet.'}</KV><KV k="App Version">{r.device?.app_version}</KV><KV k="Last Seen">{dt(r.device?.last_seen_at)}</KV>
            </Section>
          </div>
          {!edit && (r.can.edit || r.can.delete) && (
            <div className={styles.cardActions}>
              {r.can.edit && <button type="button" className={styles.iconAct} title="Edit Customer" aria-label="Edit Customer" onClick={() => { setError(''); setEdit({ ...r }); }}><PencilIcon size={18} aria-hidden="true" /></button>}
              {r.can.delete && <button type="button" className={`${styles.iconAct} ${styles.iconDanger}`} title="Delete Customer" aria-label="Delete Customer" onClick={() => { setError(''); setConfirm(true); }}><TrashIcon size={18} aria-hidden="true" /></button>}
            </div>
          )}
          {edit && (
            <div className={styles.footer}><span className={styles.grow}>Editing — nothing is saved until you press Save Changes.</span>
              <button type="button" className={`${styles.btn} ${styles.ghost}`} disabled={busy} onClick={() => { setEdit(null); setError(''); }}>Cancel</button>
              <button type="button" className={styles.btn} disabled={busy} onClick={save}>{busy ? 'Saving…' : 'Save Changes'}</button></div>
          )}
        </div>
      )}
      {activate && r && (
        <ActivateLicenseDialog customer={{ name: r.name, email: r.email, serial: r.tally_serial }}
          extending={r.license?.type === 'Trial' && r.license.status === 'ACTIVE'} currentExpiry={r.license?.expires_at}
          initialPaid={Boolean(r.license?.paid)} busy={busy} error={error} onClose={() => { setActivate(false); setError(''); }} onSave={saveLicense} />
      )}
      {confirm && (
        <Modal title="Delete Customer" onClose={busy ? () => {} : () => setConfirm(false)}>
          <p>Permanently delete <strong>{r.name}</strong> ({r.tally_serial})? The licence, devices and usage history are removed. This cannot be undone.</p>
          {error && <p role="alert" className={styles.err}>{error}</p>}
          <div className={styles.actions} style={{ justifyContent: 'flex-end' }}>
            <button type="button" className={`${styles.btn} ${styles.ghost}`} disabled={busy} onClick={() => setConfirm(false)}>Cancel</button>
            <button type="button" className={`${styles.btn} ${styles.danger}`} disabled={busy} onClick={remove}>{busy ? 'Deleting…' : 'Delete Customer'}</button>
          </div>
        </Modal>
      )}
    </Drawer>
  );
}
