import form from './ProjectForm.module.css';

export const TALLY_REQUIRED_OPTIONS = [[true, 'Yes – verify Tally Serial, Edition, TSS and Administrator'], [false, 'No – API customers without Tally verification']];

// The one "Tally Integration Required *" dropdown, shared by Create Project and Edit Project.
export default function TallyRequiredSelect({ value, onChange, error, className }) {
  return (
    <label className={className || form.field}><span>Tally Integration Required<b className={form.req}> *</b></span>
      <select value={String(!!value)} onChange={(e) => onChange(e.target.value === 'true')}>{TALLY_REQUIRED_OPTIONS.map(([v, l]) => <option key={String(v)} value={String(v)}>{l}</option>)}</select>
      {error && <span>{[].concat(error)[0]}</span>}
    </label>
  );
}
