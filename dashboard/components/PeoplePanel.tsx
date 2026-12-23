"use client";

// BRAND.md: "Settings Forms", "Data States and Evidence".

import { useState } from "react";
import { SkeletonCard } from "@/components/SkeletonCard";
import { Badge, Button, Card, Field, LoadError, Notice, Select, ShownOnce, Table, errorText } from "@/components/ui";
import { AccessReviewPanel } from "@/components/AccessReviewPanel";
import { fetchUsers, inviteUser, renewInvite, updateUser } from "@/lib/api/users";
import { demoUsers } from "@/lib/demo/settings";
import { useLive, useSession } from "@/lib/hooks/useLive";
import { ROLES } from "@/lib/roles";
import type { Role } from "@/lib/types";

const EMPTY = { email: "", name: "", role: "viewer" as Role };

export function PeoplePanel() {
  const { token, isDemo } = useSession();
  const { data, error, refetch } = useLive(["users"], fetchUsers, demoUsers);
  const [form, setForm] = useState(EMPTY);
  const [link, setLink] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  if (error) return <LoadError what="People" error={error} onRetry={refetch} />;
  if (!data) return <SkeletonCard />;

  const showLink = (invite: string) => setLink(`${window.location.origin}/set-password#${invite}`);

  async function run(action: () => Promise<unknown>) {
    setProblem(null);
    try {
      await action();
      refetch();
    } catch (e) {
      setProblem(errorText(e));
    }
  }

  return (
    <div style={{ display: "grid", gap: 20 }}>
      {problem && <Notice tone="error" title="The request failed">{problem}</Notice>}
      {link && <ShownOnce title="Send this link to the person. It works once, for 7 days" value={link} onDone={() => setLink(null)} />}
      <Card>
        <form
          style={{ display: "flex", gap: 16, alignItems: "end", flexWrap: "wrap" }}
          onSubmit={(e) => {
            e.preventDefault();
            void run(async () => {
              showLink((await inviteUser(form, token)).invite_token);
              setForm(EMPTY);
            });
          }}
        >
          <Field label="Name" required value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
          <Field label="Work email" type="email" required value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} />
          <Select label="Role" options={ROLES} value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value as Role })} />
          <Button type="submit" disabled={isDemo}>Invite</Button>
        </form>
      </Card>
      <Table
        label="People"
        head={["Name", "Email", "Role", "Access", ""]}
        rows={data.map((u) => ({
          key: u.id,
          cells: [
            u.name,
            u.email,
            <Select key="r" label={`Role of ${u.name}`} options={ROLES} value={u.role} disabled={isDemo || !u.is_active} onChange={(e) => void run(() => updateUser(u.id, { role: e.target.value as Role }, token))} />,
            <Badge key="a" tone={!u.is_active ? "error" : u.has_password ? "success" : "info"}>
              {!u.is_active ? "removed" : u.has_password ? "active" : "invited"}
            </Badge>,
            <span key="b" style={{ display: "flex", gap: 8 }}>
              {u.is_active && (
                <Button variant="secondary" disabled={isDemo} onClick={() => void run(async () => showLink((await renewInvite(u.id, token)).invite_token))}>
                  New link
                </Button>
              )}
              <Button variant={u.is_active ? "danger" : "secondary"} disabled={isDemo} onClick={() => void run(() => updateUser(u.id, { is_active: !u.is_active }, token))}>
                {u.is_active ? "Remove access" : "Restore access"}
              </Button>
            </span>,
          ],
        }))}
      />
      {/* A changed person must be checked again */}
      <AccessReviewPanel key={data.map((u) => u.id + u.role + u.is_active).join()} />
    </div>
  );
}
