import { useEffect, useState } from 'react';
import Drawer from '../../components/Drawer';
import Modal from '../../components/Modal';
import { integrationsApi } from '../../api/integrations';
import { formatDateTime } from '../../utils/date';
import styles from './UniverseCustomer.module.css';

const dt = (v) => (v ? formatDateTime(v) : '—');
const KV = ({ k, children }) => <div className={styles.kv}><span>{k}</span><span>{children || '—'}</span></div>;
const FIELDS = [['name', 'Customer Name'], ['company_name', 'Company Name'], ['email', 'Email'], ['contact_number', 'Contact Number'], ['gstin', 'GSTIN']];
const Section = ({ title, children }) => <section className={styles.section} aria-label={title}><h3>{title}</h3><div className={styles.grid}>{children}</div></section>;

/** Popup for a GSTR2Tally customer shown in the Customer List: details, edit and delete. */
export default function TallyslCustomerDrawer({ code, id, onClose, onChanged }) {
  const [r, setRec] = useState(null);
  const [error, setError] = useState('');
  const [edit, setEdit] = useState(null); // editable copy while editing
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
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

  return (
    <Drawer open onClose={onClose} wide flush titleId="tallysl-customer-title" closeLabel="Close customer" title={r ? `${r.name} · GSTR2Tally` : 'Customer'}>
      {!r && <p className={styles.body}>{error || 'Loading…'}</p>}
      {r && (
        <div className={styles.body}>
          {error && !confirm && <p role="alert" className={styles.err}>{error}</p>}
          {edit ? (
            <Section title="Customer Information">
              {FIELDS.map(([k, l]) => <label key={k} className={styles.field}>{l}<input value={edit[k] || ''} onChange={(e) => setEdit({ ...edit, [k]: e.target.value })} /></label>)}
              <div className={styles.actions}>
                <button type="button" className={styles.btn} disabled={busy} onClick={save}>{busy ? 'Saving…' : 'Save Changes'}</button>
                <button type="button" className={`${styles.btn} ${styles.ghost}`} disabled={busy} onClick={() => { setEdit(null); setError(''); }}>Cancel</button>
              </div>
            </Section>
          ) : (
          <Section title="Customer Information">
            <KV k="Customer Name">{r.name}</KV><KV k="Company Name">{r.company_name}</KV><KV k="Email">{r.email}</KV>
            <KV k="Contact Number">{r.contact_number}</KV><KV k="GSTIN">{r.gstin}</KV><KV k="Tally Serial / User ID">{r.tally_serial}</KV>
            <KV k="Registered">{dt(r.registered_at)}</KV>
          </Section>
          )}
          {!edit && (r.can.edit || r.can.delete) && (
            <div className={styles.actions}>
              {r.can.edit && <button type="button" className={styles.btn} onClick={() => { setError(''); setEdit({ ...r }); }}>Edit Customer</button>}
              {r.can.delete && <button type="button" className={`${styles.btn} ${styles.danger}`} onClick={() => { setError(''); setConfirm(true); }}>Delete Customer</button>}
            </div>
          )}
          <Section title="License">
            <KV k="License Type">{r.license?.type}</KV><KV k="License Status">{r.license?.status}</KV><KV k="Activated">{dt(r.license?.activated_at)}</KV>
            <KV k="Expiry">{r.license?.type === 'Lifetime' ? 'No expiry' : dt(r.license?.expires_at)}</KV>
          </Section>
          <Section title="Tally Details">
            <KV k="Edition">{r.tally?.edition}</KV><KV k="TSS Expiry">{r.tally?.tss_expiry_date}</KV>
            <KV k="License Administrator">{r.tally?.license_administrator}</KV><KV k="Gateway Server">{r.tally?.gateway_server}</KV>
          </Section>
          <Section title="Device">
            <KV k="Active Device">{r.device?.name}</KV><KV k="App Version">{r.device?.app_version}</KV><KV k="Last Seen">{dt(r.device?.last_seen_at)}</KV>
          </Section>
        </div>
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
