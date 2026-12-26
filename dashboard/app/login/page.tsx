"use client";

import type { Route } from "next";
import { Suspense, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { Button, Card, Field, Notice } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { signIn } from "@/lib/api/users";
import { useAuthStore } from "@/lib/store/auth";

function signInError(error: unknown): string {
  if (error instanceof ApiError && error.status < 500) {
    return error.detail ?? "Check the email address and try again.";
  }
  return "The service cannot be reached. Try again in a moment.";
}

function LoginForm() {
  const router = useRouter();
  const params = useSearchParams();
  const login = useAuthStore((s) => s.login);
  const enterDemo = useAuthStore((s) => s.enterDemo);

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  function handleDemo() {
    enterDemo();
    router.push("/today");
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setLoading(true);

    try {
      if (!email || !password) {
        setError("Email and password are required.");
        return;
      }
      login(await signIn(email, password));

      // Only follow paths inside this app, never another site
      const next = params.get("next") ?? "";
      const isInternal = /^\/(?![/\\])/.test(next);
      router.push((isInternal ? next : "/today") as Route);
    } catch (err) {
      setError(signInError(err));
    } finally {
      setLoading(false);
    }
  }

  return (
    <main style={{ minHeight: "100vh", display: "grid", placeItems: "center", padding: "32px 16px", background: "var(--primary)" }}>
      <div style={{ width: "100%", maxWidth: 420 }}>
        <div style={{ textAlign: "center", marginBottom: 28, color: "var(--primary-10)" }}>
          <span className="ui-logo" style={{ fontSize: 36 }}>h<em>armoni</em></span>
          <p style={{ margin: "10px 0 0" }}>Know which accounts need contact, and which need a pause.</p>
        </div>
        <Card>
          <h1 className="ui-h2" style={{ marginBottom: 20 }}>Sign in to your workspace</h1>
          <form onSubmit={handleSubmit} noValidate style={{ display: "grid", gap: 16 }}>
            <Field label="Work email" type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
            <Field label="Password" type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
            {error && <Notice tone="error" title={error} />}
            <Button type="submit" disabled={loading}>{loading ? "Signing in…" : "Sign in"}</Button>
          </form>
          <div style={{ display: "grid", gap: 8, marginTop: 20, paddingTop: 20, borderTop: "1px solid var(--line)", textAlign: "center" }}>
            <Button variant="secondary" onClick={handleDemo}>Try live demo</Button>
            <span style={{ fontSize: 13, color: "var(--mid)" }}>12 synthetic accounts, no login required</span>
          </div>
        </Card>
      </div>
    </main>
  );
}

// useSearchParams needs a Suspense boundary for the page to be prerendered
export default function LoginPage() {
  return (
    <Suspense fallback={null}>
      <LoginForm />
    </Suspense>
  );
}
