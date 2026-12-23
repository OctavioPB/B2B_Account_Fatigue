"use client";

// Shared page parts. BRAND.md: "Data States and Evidence" and "Page Structure Order".

import { Eyebrow } from "@/components/Eyebrow";
import { Footer } from "@/components/Footer";
import { Nav } from "@/components/Nav";
import { ApiError } from "@/lib/api";

const FONT = "var(--fb)";
const DISPLAY = "'Fraunces', Georgia, serif";

export function Page({
  nav,
  title,
  accent,
  subtitle,
  stats,
  children,
}: {
  nav: string;
  title: string;
  accent: string;
  subtitle?: React.ReactNode;
  stats?: { value: React.ReactNode; label: string }[];
  children: React.ReactNode;
}) {
  return (
    <div style={{ minHeight: "100vh", background: "var(--light)", display: "flex", flexDirection: "column" }}>
      <Nav title={nav} />
      <header
        style={{
          backgroundColor: "#003366",
          backgroundImage:
            "linear-gradient(rgba(255,255,255,.025) 1px, transparent 1px), linear-gradient(90deg, rgba(255,255,255,.025) 1px, transparent 1px)",
          backgroundSize: "48px 48px",
          padding: "48px 48px 40px",
        }}
      >
        <div style={{ maxWidth: 1300, margin: "0 auto" }}>
          <h1 style={{ fontFamily: DISPLAY, fontSize: 40, fontWeight: 300, color: "#ffffff", margin: 0, lineHeight: 1.2 }}>
            {title} <em style={{ fontStyle: "italic", color: "var(--gold-light)" }}>{accent}</em>
          </h1>
          {subtitle && (
            <p style={{ fontFamily: FONT, fontSize: 13, color: "rgba(255,255,255,0.6)", marginTop: 12, maxWidth: 640, lineHeight: 1.7 }}>
              {subtitle}
            </p>
          )}
          {stats && (
            <div style={{ display: "flex", gap: 40, marginTop: 32, flexWrap: "wrap" }}>
              {stats.map(({ value, label }) => (
                <div key={label} style={{ borderLeft: "2px solid #C8982A", paddingLeft: 18 }}>
                  <div style={{ fontFamily: DISPLAY, fontSize: 34, fontWeight: 300, color: "#E8C46A", lineHeight: 1, marginBottom: 8 }}>
                    {value}
                  </div>
                  <div style={{ fontFamily: FONT, fontSize: 12, color: "rgba(255,255,255,0.5)", lineHeight: 1.55 }}>{label}</div>
                </div>
              ))}
            </div>
          )}
        </div>
      </header>
      <main style={{ flex: 1, maxWidth: 1300, margin: "0 auto", width: "100%", padding: "40px 48px" }}>{children}</main>
      <Footer />
    </div>
  );
}

export function Section({
  eyebrow,
  title,
  accent,
  description,
  children,
}: {
  eyebrow: string;
  title: string;
  accent: string;
  description?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <section style={{ marginBottom: 48 }}>
      <Eyebrow>{eyebrow}</Eyebrow>
      <h2 style={{ fontFamily: DISPLAY, fontSize: 22, fontWeight: 300, color: "#0a1628", margin: "0 0 4px", lineHeight: 1.25 }}>
        {title} <em style={{ fontStyle: "italic", color: "var(--gold)" }}>{accent}</em>
      </h2>
      {description && (
        <p style={{ fontFamily: FONT, fontSize: 13, color: "var(--mid)", margin: "0 0 20px", lineHeight: 1.65 }}>{description}</p>
      )}
      {children}
    </section>
  );
}

export function Card({ children, accent = "var(--gold)" }: { children: React.ReactNode; accent?: string }) {
  return (
    <div style={{ backgroundColor: "#ffffff", borderRadius: 12, boxShadow: "0 1px 4px rgba(0,51,102,0.08)", overflow: "hidden" }}>
      <div style={{ height: 3, backgroundColor: accent }} />
      <div style={{ padding: "20px 24px" }}>{children}</div>
    </div>
  );
}

export function StatCard({ label, value, note, accent = "var(--gold)" }: { label: string; value: React.ReactNode; note?: React.ReactNode; accent?: string }) {
  return (
    <div style={{ backgroundColor: "#ffffff", borderRadius: 12, boxShadow: "0 1px 4px rgba(0,51,102,0.08)", padding: "20px 24px", display: "flex", gap: 14 }}>
      <div style={{ width: 3, backgroundColor: accent, borderRadius: 2, flexShrink: 0 }} />
      <div>
        <div style={{ fontFamily: DISPLAY, fontSize: 32, fontWeight: 300, color: "var(--dark)" }}>{value}</div>
        <div style={{ fontFamily: FONT, fontSize: 10, letterSpacing: "3px", textTransform: "uppercase", color: "var(--mid)" }}>{label}</div>
        {note && <div style={{ fontFamily: FONT, fontSize: 11, color: "var(--mid)", marginTop: 8 }}>{note}</div>}
      </div>
    </div>
  );
}

export type Tone = "info" | "success" | "warning" | "error" | "neutral";

const TONES: Record<Tone, { bg: string; text: string; dot: string }> = {
  info: { bg: "#E0EAF4", text: "#001F4D", dot: "#003366" },
  success: { bg: "#E0F7EF", text: "#0D5C3A", dot: "#27B97C" },
  warning: { bg: "#FEF0E6", text: "#7A3800", dot: "#F07020" },
  error: { bg: "#FDEAEA", text: "#7A1020", dot: "#E03448" },
  neutral: { bg: "#F0EBF9", text: "#3D1F70", dot: "#7C4DBD" },
};

export function Badge({ tone, children }: { tone: Tone; children: React.ReactNode }) {
  const { bg, text, dot } = TONES[tone];
  return (
    <span style={{ display: "inline-flex", alignItems: "center", gap: 6, backgroundColor: bg, color: text, borderRadius: 20, padding: "4px 12px", fontFamily: FONT, fontSize: 10, fontWeight: 500 }}>
      <span style={{ width: 6, height: 6, borderRadius: "50%", backgroundColor: dot, flexShrink: 0 }} />
      {children}
    </span>
  );
}

export function Notice({ tone, title, children }: { tone: Tone; title: string; children?: React.ReactNode }) {
  const { bg, text, dot } = TONES[tone];
  return (
    <div
      role={tone === "error" ? "alert" : "status"}
      style={{ backgroundColor: bg, color: text, borderLeft: `3px solid ${dot}`, borderRadius: "0 8px 8px 0", padding: "14px 18px", fontFamily: FONT, fontSize: 13, lineHeight: 1.65 }}
    >
      <strong style={{ fontWeight: 600 }}>{title}</strong>
      {children && <div style={{ marginTop: 4 }}>{children}</div>}
    </div>
  );
}

export function Unknown() {
  return <span style={{ fontFamily: FONT, fontSize: 13, color: "var(--mid)" }}>Not computed yet</span>;
}

type ButtonProps = React.ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "primary" | "secondary" | "danger" };

export function Button({ variant = "primary", style, disabled, ...props }: ButtonProps) {
  const look: Record<string, React.CSSProperties> = {
    primary: { backgroundColor: "var(--primary)", color: "#ffffff", border: "1px solid var(--primary)" },
    secondary: { backgroundColor: "#ffffff", color: "var(--primary)", border: "1px solid var(--primary-10)" },
    danger: { backgroundColor: "#ffffff", color: "#7A1020", border: "1px solid #FDEAEA" },
  };
  return (
    <button
      type="button"
      disabled={disabled}
      style={{ borderRadius: 6, padding: "8px 18px", fontFamily: FONT, fontSize: 11, fontWeight: 600, cursor: disabled ? "not-allowed" : "pointer", opacity: disabled ? 0.55 : 1, ...look[variant], ...style }}
      {...props}
    />
  );
}

export function Field({ label, hint, ...props }: React.InputHTMLAttributes<HTMLInputElement> & { label: string; hint?: string }) {
  return (
    <label style={{ display: "block", fontFamily: FONT, fontSize: 12, color: "var(--dark)" }}>
      <span style={{ display: "block", fontWeight: 600, marginBottom: 6 }}>{label}</span>
      <input
        style={{ width: "100%", boxSizing: "border-box", border: "1px solid var(--primary-10)", borderRadius: 6, padding: "10px 12px", fontFamily: FONT, fontSize: 13, backgroundColor: "#ffffff" }}
        {...props}
      />
      {hint && <span style={{ display: "block", color: "var(--mid)", fontSize: 11, marginTop: 4 }}>{hint}</span>}
    </label>
  );
}

export function Select({ label, options, ...props }: React.SelectHTMLAttributes<HTMLSelectElement> & { label: string; options: { value: string; label: string }[] }) {
  return (
    <select
      aria-label={label}
      style={{ border: "1px solid var(--primary-10)", borderRadius: 6, padding: "9px 12px", fontFamily: FONT, fontSize: 13, backgroundColor: "#ffffff" }}
      {...props}
    >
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
      <code style={{ display: "block", fontFamily: "Courier New", fontSize: 12, background: "var(--light)", padding: 10, margin: "8px 0", wordBreak: "break-all" }}>{value}</code>
      <Button variant="secondary" onClick={() => void navigator.clipboard.writeText(value)}>Copy</Button>{" "}
      <Button variant="secondary" onClick={onDone}>Done</Button>
    </Notice>
  );
}

export function Table({ head, rows, label }: { head: React.ReactNode[]; rows: { key: string; cells: React.ReactNode[] }[]; label: string }) {
  return (
    <div style={{ backgroundColor: "#ffffff", borderRadius: 12, boxShadow: "0 1px 4px rgba(0,51,102,0.08)", overflow: "hidden" }}>
      <div style={{ height: 3, backgroundColor: "var(--gold)" }} />
      <div style={{ overflowX: "auto" }}>
        <table aria-label={label} style={{ width: "100%", borderCollapse: "collapse", fontFamily: FONT, fontSize: 13 }}>
          <thead>
            <tr>
              {head.map((cell, i) => (
                <th key={i} style={{ backgroundColor: "var(--primary)", color: "rgba(255,255,255,0.9)", textAlign: "left", padding: "12px 16px", fontSize: 10, letterSpacing: "2px", textTransform: "uppercase", fontWeight: 500, whiteSpace: "nowrap" }}>
                  {cell}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, i) => (
              <tr key={row.key} style={{ backgroundColor: i % 2 === 0 ? "#ffffff" : "var(--primary-10)" }}>
                {row.cells.map((cell, j) => (
                  <td key={j} style={{ padding: "12px 16px", borderBottom: "1px solid var(--primary-10)", verticalAlign: "top" }}>
                    {cell}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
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
