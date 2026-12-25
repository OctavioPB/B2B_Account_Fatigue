"use client";

// Shared page parts. Their styles are in app/globals.css.

import { useId, useRef } from "react";
import { Footer } from "@/components/Footer";
import { Nav } from "@/components/Nav";
import { ApiError } from "@/lib/api";

/** Menu, content and footer. Most pages use Page. */
export function Shell({ children }: { children: React.ReactNode }) {
  return (
    <div className="ui-shell">
      <Nav />
      {children}
      <Footer />
    </div>
  );
}

export function Page({ title, subtitle, stats, children }: {
  title: string;
  subtitle?: React.ReactNode;
  stats?: { value: React.ReactNode; label: string }[];
  children: React.ReactNode;
}) {
  return (
    <Shell>
      <main id="content" className="ui-page">
        <div className="ui-page-head">
          <h1 className="ui-page-title">{title}</h1>
          {subtitle && <p className="ui-page-sub">{subtitle}</p>}
          {stats && <div className="ui-stats">{stats.map((s) => <StatCard key={s.label} {...s} />)}</div>}
        </div>
        {children}
      </main>
    </Shell>
  );
}

export function Section({ title, description, children }: { title: string; description?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section className="ui-section">
      <h2>{title}</h2>
      {description && <p>{description}</p>}
      <div className="ui-section-body">{children}</div>
    </section>
  );
}

export function Card({ children }: { children: React.ReactNode }) {
  return <div className="ui-card">{children}</div>;
}

export function StatCard({ label, value, note, tone }: { label: string; value: React.ReactNode; note?: React.ReactNode; tone?: Tone }) {
  return (
    <div className="ui-card">
      <div className="ui-stat-label">{label}</div>
      <div className="ui-stat-value" style={tone && { color: TONES[tone].text }}>{value}</div>
      {note && <div className="ui-stat-note">{note}</div>}
    </div>
  );
}

/** A share from 0 to 100, next to the number that it draws. */
export function Meter({ value, color }: { value: number; color: string }) {
  return (
    <div className="ui-track" aria-hidden>
      <span style={{ width: `${Math.min(100, Math.max(0, value))}%`, background: color }} />
    </div>
  );
}

export function Tabs<K extends string>({ label, tabs, value, onChange, children }: {
  label: string;
  tabs: Record<K, string>;
  value: K;
  onChange: (key: K) => void;
  children: React.ReactNode;
}) {
  const id = useId();
  const list = useRef<HTMLDivElement>(null);
  const keys = Object.keys(tabs) as K[];

  function onKeyDown(e: React.KeyboardEvent) {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
    if (!step) return;
    e.preventDefault();
    const next = (keys.indexOf(value) + step + keys.length) % keys.length;
    onChange(keys[next]!);
    (list.current?.children[next] as HTMLElement | undefined)?.focus();
  }

  return (
    <>
      <div ref={list} role="tablist" aria-label={label} className="ui-tabs" onKeyDown={onKeyDown}>
        {keys.map((key) => (
          <button key={key} type="button" role="tab" id={`${id}-${key}`} aria-selected={key === value} aria-controls={`${id}-panel`} tabIndex={key === value ? 0 : -1} onClick={() => onChange(key)}>
            {tabs[key]}
          </button>
        ))}
      </div>
      <div role="tabpanel" id={`${id}-panel`} aria-labelledby={`${id}-${value}`}>{children}</div>
    </>
  );
}

export type Tone = "info" | "success" | "warning" | "error" | "neutral";

const TONES: Record<Tone, { bg: string; text: string }> = {
  info: { bg: "#E0EAF4", text: "#001F4D" },
  success: { bg: "#E0F7EF", text: "#0D5C3A" },
  warning: { bg: "#FEF0E6", text: "#7A3800" },
  error: { bg: "#FDEAEA", text: "#7A1020" },
  neutral: { bg: "#F0EBF9", text: "#3D1F70" },
};

export function Badge({ tone, children }: { tone: Tone; children: React.ReactNode }) {
  const { bg, text } = TONES[tone];
  return <span className="ui-badge" style={{ background: bg, color: text }}>{children}</span>;
}

export function Notice({ tone, title, children }: { tone: Tone; title: string; children?: React.ReactNode }) {
  const { bg, text } = TONES[tone];
  return (
    <div role={tone === "error" ? "alert" : "status"} className="ui-notice" style={{ background: bg, color: text }}>
      <strong style={{ fontWeight: 600 }}>{title}</strong>
      {children && <div style={{ marginTop: 4 }}>{children}</div>}
    </div>
  );
}

export function Unknown() {
  return <span style={{ fontSize: "var(--text-m)", fontWeight: 400, color: "var(--mid)" }}>Not computed yet</span>;
}

type ButtonProps = React.ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "primary" | "secondary" | "danger" };

export function Button({ variant = "primary", ...props }: ButtonProps) {
  return <button type="button" className={variant === "primary" ? "ui-btn" : `ui-btn ui-btn-${variant}`} {...props} />;
}

export function Field({ label, hint, ...props }: React.InputHTMLAttributes<HTMLInputElement> & { label: string; hint?: string }) {
  return (
    <label className="ui-field">
      <span>{label}</span>
      <input className="ui-input" {...props} />
      {hint && <small>{hint}</small>}
    </label>
  );
}

export function Select({ label, options, ...props }: React.SelectHTMLAttributes<HTMLSelectElement> & { label: string; options: { value: string; label: string }[] }) {
  return (
    <select aria-label={label} className="ui-input" {...props}>
      {options.map((o) => (
        <option key={o.value} value={o.value}>{o.label}</option>
      ))}
    </select>
  );
}

/** A value that is shown once, such as a signing secret or an invitation link. */
export function ShownOnce({ title, value, onDone }: { title: string; value: string; onDone: () => void }) {
  return (
    <Notice tone="warning" title={title}>
      <code style={{ display: "block", fontFamily: "Courier New", fontSize: 14, background: "var(--light)", padding: 10, margin: "8px 0", wordBreak: "break-all" }}>{value}</code>
      <Button variant="secondary" onClick={() => void navigator.clipboard.writeText(value)}>Copy</Button>{" "}
      <Button variant="secondary" onClick={onDone}>Done</Button>
    </Notice>
  );
}

export function Table({ head, rows, label }: { head: React.ReactNode[]; rows: { key: string; cells: React.ReactNode[] }[]; label: string }) {
  return (
    <div className="ui-table-box">
      <table aria-label={label} className="ui-table">
        <thead>
          <tr>{head.map((cell, i) => <th key={i} scope="col">{cell}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.key}>{row.cells.map((cell, i) => <td key={i}>{cell}</td>)}</tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Text for a failed request, without internal details. */
export function errorText(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 401) return "Your session ended. Sign in again.";
    if (error.status === 403) return "Your role does not allow this.";
    if (error.status === 404) return "It does not exist or was removed.";
    if (error.status === 429) return "Too many requests. Wait a minute.";
    if (error.status < 500 && error.detail) return error.detail;
    return "The service had a problem.";
  }
  return "The service cannot be reached.";
}

export function LoadError({ what, error, onRetry }: { what: string; error: unknown; onRetry?: () => void }) {
  return (
    <Notice tone="error" title={`${what} could not be loaded`}>
      {errorText(error)}
      {onRetry && (
        <div style={{ marginTop: 10 }}>
          <Button variant="secondary" onClick={onRetry}>
            Try again
          </Button>
        </div>
      )}
    </Notice>
  );
}
