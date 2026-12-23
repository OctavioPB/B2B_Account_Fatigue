"use client";

// Opened from an invitation. BRAND.md: "Settings Forms", "Data States and Evidence".
// The one-time token is after the #, so it never reaches a server log.

import Link from "next/link";
import { useState } from "react";
import { Button, Card, Field, Notice, errorText } from "@/components/ui";
import { setPassword } from "@/lib/api/users";

const MIN_LENGTH = 12;

export default function SetPasswordPage() {
  const [password, setValue] = useState("");
  const [state, setState] = useState<"form" | "sending" | "done">("form");
  const [problem, setProblem] = useState<string | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setState("sending");
    setProblem(null);
    try {
      await setPassword(window.location.hash.slice(1), password);
      window.history.replaceState(null, "", window.location.pathname);
      setState("done");
    } catch (error) {
      setProblem(errorText(error));
      setState("form");
    }
  }

  return (
    <main style={{ minHeight: "100vh", background: "var(--primary)", display: "grid", placeItems: "center", padding: 24 }}>
      <div style={{ width: "100%", maxWidth: 420 }}>
        <Card>
          <h1 style={{ fontFamily: "'Fraunces', Georgia, serif", fontSize: 22, fontWeight: 300, margin: "0 0 20px" }}>
            Choose your <em style={{ color: "var(--gold)" }}>password</em>
          </h1>
          {state === "done" ? (
            <Notice tone="success" title="Your password is set">
              <Link href="/login">Sign in →</Link>
            </Notice>
          ) : (
            <form onSubmit={(e) => void submit(e)} style={{ display: "grid", gap: 16 }}>
              <Field label="Password" type="password" autoComplete="new-password" required minLength={MIN_LENGTH} hint={`At least ${MIN_LENGTH} characters`} value={password} onChange={(e) => setValue(e.target.value)} />
              {problem && <Notice tone="error" title="The password was not set">{problem}</Notice>}
              <Button type="submit" disabled={state === "sending" || password.length < MIN_LENGTH}>Set password</Button>
            </form>
          )}
        </Card>
      </div>
    </main>
  );
}
