"use client";

// BRAND.md: "Agent Results and Approvals", approved content.

import { useState } from "react";
import { small, text } from "@/components/AgentParts";
import { SkeletonCard } from "@/components/SkeletonCard";
import { Button, Card, Field, LoadError, Notice, Section, Table, errorText } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { addContent, fetchContent, removeContent } from "@/lib/api/agents";
import { demoContent } from "@/lib/demo/agents";
import { useLive, useSession } from "@/lib/hooks/useLive";

const DEPARTMENTS = ["finance", "technology", "procurement", "legal", "marketing", "sales", "operations", "people", "product"];

export function ContentPanel() {
  const { token, isDemo } = useSession();
  const { data, error, refetch } = useLive(["approved-content"], fetchContent, demoContent);
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [departments, setDepartments] = useState<string[]>([]);
  const [problem, setProblem] = useState<string | null>(null);

  if (error instanceof ApiError && error.status === 503) return null;

  async function act(work: () => Promise<unknown>) {
    setProblem(null);
    try {
      await work();
      refetch();
    } catch (e) {
      setProblem(errorText(e));
    }
  }

  async function add(e: React.FormEvent) {
    e.preventDefault();
    await act(async () => {
      await addContent({ title, body, departments }, token);
      setTitle("");
      setBody("");
      setDepartments([]);
    });
  }

  return (
    <Section eyebrow="Agents" title="Approved" accent="content" description="Only this text can appear in a consensus kit. Add what your company already gives to customers.">
      {error ? (
        <LoadError what="The approved content" error={error} onRetry={refetch} />
      ) : !data ? (
        <SkeletonCard />
      ) : (
        <div style={{ display: "grid", gap: 20 }}>
          {data.length === 0 ? (
            <Notice tone="info" title="No approved content yet" />
          ) : (
            <Table
              label="Approved content"
              head={["Title", "For", "Added by", ""]}
              rows={data.map((c) => ({
                key: c.id,
                cells: [
                  <details key="t"><summary>{c.title}</summary><div style={{ ...small, whiteSpace: "pre-wrap", marginTop: 8 }}>{c.body}</div></details>,
                  c.departments.length > 0 ? c.departments.join(", ") : "everyone",
                  c.created_by,
                  <Button key="r" variant="danger" aria-label={`Remove ${c.title}`} disabled={isDemo} onClick={() => void act(() => removeContent(c.id, token))}>Remove</Button>,
                ],
              }))}
            />
          )}
          <Card>
            <form onSubmit={(e) => void add(e)} style={{ ...text, display: "grid", gap: 14 }}>
              <Field label="Title" required maxLength={150} value={title} onChange={(e) => setTitle(e.target.value)} />
              <label style={{ fontSize: 12 }}>
                <span style={{ display: "block", fontWeight: 600, marginBottom: 6 }}>Text</span>
                <textarea
                  required
                  minLength={20}
                  maxLength={4000}
                  rows={5}
                  value={body}
                  onChange={(e) => setBody(e.target.value)}
                  style={{ ...text, width: "100%", boxSizing: "border-box", border: "1px solid var(--primary-10)", borderRadius: 6, padding: "10px 12px" }}
                />
              </label>
              <fieldset style={{ border: "none", padding: 0, margin: 0, display: "flex", gap: 14, flexWrap: "wrap" }}>
                <legend style={{ fontSize: 12, fontWeight: 600, marginBottom: 6 }}>Only for these departments. None selected: everyone</legend>
                {DEPARTMENTS.map((d) => (
                  <label key={d} style={{ fontSize: 12 }}>
                    <input
                      type="checkbox"
                      checked={departments.includes(d)}
                      onChange={(e) => setDepartments(e.target.checked ? [...departments, d] : departments.filter((x) => x !== d))}
                    />{" "}
                    {d}
                  </label>
                ))}
              </fieldset>
              <div><Button type="submit" disabled={isDemo}>Add content</Button></div>
            </form>
          </Card>
          {problem && <Notice tone="error" title="The content was not changed">{problem}</Notice>}
        </div>
      )}
    </Section>
  );
}
