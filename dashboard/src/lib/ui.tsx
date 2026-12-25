import { type FormEvent, type ReactNode, useId, useRef, useState } from "react";

import type { Loaded } from "./api.ts";
import { explain, useLanguage } from "./i18n.tsx";

export function Problem({ error }: { error: unknown }) {
  const { t } = useLanguage();
  return error ? (
    <p role="alert" className="error">
      {explain(error, t)}
    </p>
  ) : null;
}

export function Card({ title, actions, children }: { title?: ReactNode; actions?: ReactNode; children: ReactNode }) {
  return (
    <section className="card">
      {(title || actions) && (
        <div className="card-head">
          {title && <h2>{title}</h2>}
          {actions && <div className="actions">{actions}</div>}
        </div>
      )}
      {children}
    </section>
  );
}

/** Shows the data, or why it is not there. */
export function Show<T>({ of, children }: { of: Pick<Loaded<T>, "data" | "error">; children: (data: T) => ReactNode }) {
  const { t } = useLanguage();
  if (of.data === undefined) return of.error ? <Problem error={of.error} /> : <p className="muted" role="status">{t("در حال دریافت…", "Loading…")}</p>;
  return (
    <>
      <Problem error={of.error} />
      {children(of.data)}
    </>
  );
}

/** Runs an action once at a time and shows its failure next to the button. */
export function Action({
  run,
  children,
  confirm,
  kind = "secondary",
}: {
  run: () => Promise<unknown>;
  children: ReactNode;
  confirm?: string;
  kind?: "primary" | "secondary" | "danger";
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  return (
    <span className="action">
      <button
        type="button"
        className={kind}
        disabled={busy}
        onClick={async () => {
          if (confirm && !window.confirm(confirm)) return;
          setBusy(true);
          setError(undefined);
          try {
            await run();
          } catch (failure) {
            setError(failure);
          } finally {
            setBusy(false);
          }
        }}
      >
        {children}
      </button>
      <Problem error={error} />
    </span>
  );
}

export interface FieldSpec {
  name: string;
  label: string;
  type?: "text" | "number" | "email" | "url" | "date" | "datetime-local" | "textarea" | "checkbox" | "lines";
  options?: [value: string, label: string][];
  value?: string | number | boolean | string[] | null;
  required?: boolean;
  hint?: string;
  min?: number;
  max?: number;
}
export type Values = Record<string, any>;

function read(field: FieldSpec, form: FormData): unknown {
  const raw = String(form.get(field.name) ?? "").trim();
  switch (field.type) {
    case "checkbox":
      return form.has(field.name);
    case "lines":
      return raw.split(/\s+/).filter(Boolean);
    case "number":
      return raw === "" ? null : Number(raw);
    case "datetime-local":
      return raw === "" ? null : new Date(raw).toISOString();
    default:
      // An optional field that is left empty means "nothing", a required one never gets here empty.
      return raw === "" ? null : raw;
  }
}

export function Form({
  fields,
  submit,
  button,
  keep = false,
  children,
}: {
  fields: FieldSpec[];
  submit: (values: Values) => Promise<unknown>;
  button: string;
  /** Keep the values after success (for edit forms). */
  keep?: boolean;
  children?: ReactNode;
}) {
  const { t } = useLanguage();
  const id = useId();
  const form = useRef<HTMLFormElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  const [done, setDone] = useState(false);

  async function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const data = new FormData(event.currentTarget);
    setBusy(true);
    setError(undefined);
    setDone(false);
    try {
      await submit(Object.fromEntries(fields.map((field) => [field.name, read(field, data)])));
      setDone(true);
      if (!keep) form.current?.reset();
    } catch (failure) {
      setError(failure);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form ref={form} onSubmit={send} className="form">
      {fields.map((field) => {
        const common = {
          id: `${id}-${field.name}`,
          name: field.name,
          required: field.required,
          "aria-describedby": field.hint ? `${id}-${field.name}-hint` : undefined,
        };
        const value = Array.isArray(field.value) ? field.value.join("\n") : (field.value ?? "");
        const label = <label htmlFor={common.id}>{field.label}</label>;
        return (
          <div key={field.name} className={field.type === "checkbox" ? "field check" : "field"}>
            {field.type !== "checkbox" && label}
            {field.options ? (
              <select {...common} defaultValue={String(value)}>
                {field.options.map(([key, text]) => (
                  <option key={key} value={key}>
                    {text}
                  </option>
                ))}
              </select>
            ) : field.type === "textarea" || field.type === "lines" ? (
              <textarea {...common} rows={field.type === "lines" ? 2 : 4} dir={field.type === "lines" ? "ltr" : "auto"} defaultValue={String(value)} />
            ) : field.type === "checkbox" ? (
              <input {...common} type="checkbox" defaultChecked={field.value === true} />
            ) : (
              <input {...common} type={field.type ?? "text"} min={field.min} max={field.max} dir="auto" defaultValue={String(value)} />
            )}
            {field.type === "checkbox" && label}
            {field.hint && <small id={`${id}-${field.name}-hint`}>{field.hint}</small>}
          </div>
        );
      })}
      {children}
      <div>
        <button type="submit" className="primary" disabled={busy}>
          {button}
        </button>
        {done && <span role="status" className="done">{t("انجام شد", "Done")}</span>}
      </div>
      <Problem error={error} />
    </form>
  );
}

/** A form that stays folded until it is needed. */
export function Fold({ title, children }: { title: string; children: ReactNode }) {
  return (
    <details className="fold">
      <summary>{title}</summary>
      {children}
    </details>
  );
}

export interface Column<T> {
  head: string;
  cell: (row: T) => ReactNode;
  end?: boolean;
}

export function Table<T>({ rows, columns, id, more, empty }: { rows: T[]; columns: Column<T>[]; id: (row: T) => string; more?: () => Promise<void>; empty?: string }) {
  const { t } = useLanguage();
  if (!rows.length) return <p className="muted">{empty ?? t("چیزی برای نمایش نیست.", "Nothing here yet.")}</p>;
  return (
    <>
      <div className="scroll" tabIndex={0} role="group">
        <table>
          <thead>
            <tr>
              {columns.map((column) => (
                <th key={column.head} scope="col" className={column.end ? "end" : undefined}>
                  {column.head}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={id(row)}>
                {columns.map((column) => (
                  <td key={column.head} className={column.end ? "end" : undefined}>
                    {column.cell(row)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {more && <Action run={more}>{t("بیشتر", "More")}</Action>}
    </>
  );
}

const TONES: Record<string, "good" | "warning" | "critical"> = {
  active: "good", approved: "good", operational: "good", resolved: "good", live: "good", ok: "good",
  open: "warning", degraded: "warning", maintenance: "warning", pending: "warning", submitted: "warning", in_review: "warning",
  waiting_for_user: "warning", monitoring: "warning", identified: "warning", investigating: "critical", planned: "warning",
  suspended: "critical", down: "critical", disabled: "critical", revoked: "critical", blocked: "critical", urgent: "critical", critical: "critical",
};
const STATES: Record<string, [string, string]> = {
  active: ["فعال", "Active"], approved: ["تأییدشده", "Approved"], operational: ["برقرار", "Operational"], resolved: ["حل‌شده", "Resolved"],
  open: ["باز", "Open"], closed: ["بسته", "Closed"], waiting_for_user: ["منتظر کاربر", "Waiting for user"], degraded: ["با اختلال", "Degraded"],
  down: ["قطع", "Down"], maintenance: ["در تعمیر", "Maintenance"], unknown: ["نامشخص", "Unknown"], suspended: ["تعلیق‌شده", "Suspended"],
  planned: ["برنامه‌ریزی‌شده", "Planned"], retired: ["بازنشسته", "Retired"], disabled: ["غیرفعال", "Disabled"], revoked: ["باطل‌شده", "Revoked"],
  blocked: ["مسدود", "Blocked"], investigating: ["در حال بررسی", "Investigating"], identified: ["علت پیدا شد", "Identified"],
  monitoring: ["زیر نظر", "Monitoring"], sandbox: ["آزمایشی", "Sandbox"], submitted: ["منتظر بررسی", "Submitted"], in_review: ["منتظر بررسی", "In review"],
  low: ["کم", "Low"], normal: ["معمولی", "Normal"], high: ["زیاد", "High"], urgent: ["فوری", "Urgent"],
  minor: ["جزئی", "Minor"], major: ["مهم", "Major"], critical: ["بحرانی", "Critical"], test: ["تست", "Test"], live: ["اصلی", "Live"],
  support: ["پشتیبانی", "Support"], bug: ["خطا", "Bug"], feature: ["پیشنهاد امکان", "Feature request"], feedback: ["بازخورد", "Feedback"],
};
const ICONS = { good: "✓", warning: "!", critical: "✕" };

export function useStateName() {
  const { t } = useLanguage();
  return (state: string) => (STATES[state] ? t(...STATES[state]) : state);
}

export function State({ of }: { of: string }) {
  const name = useStateName();
  const tone = TONES[of];
  return (
    <span className={`state ${tone ?? ""}`}>
      {tone && <span aria-hidden="true">{ICONS[tone]}</span>}
      {name(of)}
    </span>
  );
}

/** Secrets are shown once; the server keeps only a hash. */
export function Secret({ label, value }: { label: string; value: string }) {
  const { t } = useLanguage();
  return (
    <div className="secret" role="status">
      <strong>{label}</strong>
      <code dir="ltr">{value}</code>
      <Action run={() => navigator.clipboard.writeText(value)}>{t("کپی", "Copy")}</Action>
      <small>{t("این مقدار فقط همین یک بار نشان داده می‌شود.", "This value is shown only this once.")}</small>
    </div>
  );
}

export function Tile({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div className="tile">
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  );
}
