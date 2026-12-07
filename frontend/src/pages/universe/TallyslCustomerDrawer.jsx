import { useEffect, useState } from 'react';
import Drawer from '../../components/Drawer';
import { integrationsApi } from '../../api/integrations';
import { formatDateTime } from '../../utils/date';
import styles from './UniverseCustomer.module.css';

const dt = (v) => (v ? formatDateTime(v) : '—');
const KV = ({ k, children }) => <div className={styles.kv}><span>{k}</span><span>{children || '—'}</span></div>;
const Section = ({ title, children }) => <section className={styles.section} aria-label={title}><h3>{title}</h3><div className={styles.grid}>{children}</div></section>;

/** View-only popup for a GSTR2Tally customer shown in the Customer List: nothing here can change the record. */
export default function TallyslCustomerDrawer({ code, id, onClose }) {
  const [r, setRec] = useState(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let current = true;
    integrationsApi.universeCustomer(code, 'tallysl', id).then((d) => current && setRec(d.record), (e) => current && setError(e.message));
    return () => { current = false; };
  }, [code, id]);

  return (
    <Drawer open onClose={onClose} wide flush titleId="tallysl-customer-title" closeLabel="Close customer" title={r ? `${r.name} · GSTR2Tally (view only)` : 'Customer'}>
      {!r && <p className={styles.body}>{error || 'Loading…'}</p>}
      {r && (
        <div className={styles.body}>
          <Section title="Customer Information">
            <KV k="Customer Name">{r.name}</KV><KV k="Company Name">{r.company_name}</KV><KV k="Email">{r.email}</KV>
            <KV k="Contact Number">{r.contact_number}</KV><KV k="GSTIN">{r.gstin}</KV><KV k="Tally Serial / User ID">{r.tally_serial}</KV>
            <KV k="Registered">{dt(r.registered_at)}</KV>
          </Section>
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
    </Drawer>
  );
}
