"use client";

// BRAND.md: tables, filter chips, "Data States and Evidence".

import Link from "next/link";
import { useState } from "react";
import { AccountTable } from "@/components/AccountTable";
import { SkeletonRow } from "@/components/SkeletonCard";
import { Button, LoadError, Notice, Page } from "@/components/ui";
import { useAccountList } from "@/lib/hooks/useAccounts";
import type { AccountListItem, FatigueSeverity } from "@/lib/types";

type SortField = "domain" | "fatigue_score" | "intent_score" | "churn_probability";
const FILTERS: (FatigueSeverity | "ALL")[] = ["ALL", "CRITICAL", "HIGH", "MEDIUM", "LOW"];
const SORTS: { field: SortField; label: string }[] = [
  { field: "fatigue_score", label: "Fatigue" },
  { field: "intent_score", label: "Intent" },
  { field: "churn_probability", label: "Churn" },
  { field: "domain", label: "Name" },
];

/** Accounts without a score go last. */
function sortAccounts(items: AccountListItem[], field: SortField): AccountListItem[] {
  return [...items].sort((a, b) =>
    field === "domain" ? a.domain.localeCompare(b.domain) : (b[field] ?? -1) - (a[field] ?? -1),
  );
}

export default function AccountsPage() {
  const [page, setPage] = useState(1);
  const [filter, setFilter] = useState<FatigueSeverity | "ALL">("ALL");
  const [sort, setSort] = useState<SortField>("fatigue_score");
  const { data, isLoading, error, refetch } = useAccountList(page);
  const items = sortAccounts(
    (data?.items ?? []).filter((a) => filter === "ALL" || a.fatigue_severity === filter),
    sort,
  );
  const chip = (active: boolean): React.CSSProperties => ({
    borderRadius: 20,
    padding: "5px 14px",
    backgroundColor: active ? "var(--primary)" : "#ffffff",
    color: active ? "#ffffff" : "var(--mid)",
  });

  return (
    <Page nav="Accounts" title="Account" accent="portfolio" subtitle={data ? `${data.total} active accounts` : undefined}>
      {error ? (
        <LoadError what="Accounts" error={error} onRetry={refetch} />
      ) : isLoading || !data ? (
        Array.from({ length: 6 }).map((_, i) => <SkeletonRow key={i} />)
      ) : data.total === 0 ? (
        <Notice tone="info" title="No accounts yet">
          Accounts appear when the first events arrive. <Link href="/settings">Connect your CRM →</Link>
        </Notice>
      ) : (
        <>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 20 }}>
            {FILTERS.map((f) => (
              <Button key={f} variant="secondary" aria-pressed={filter === f} style={chip(filter === f)} onClick={() => setFilter(f)}>
                {f === "ALL" ? "All" : f.charAt(0) + f.slice(1).toLowerCase()}
              </Button>
            ))}
            <span style={{ flex: 1 }} />
            {SORTS.map((s) => (
              <Button key={s.field} variant="secondary" aria-pressed={sort === s.field} style={chip(sort === s.field)} onClick={() => setSort(s.field)}>
                {s.label}
              </Button>
            ))}
          </div>
          {items.length ? <AccountTable items={items} /> : <Notice tone="info" title="No account on this page matches the filter" />}
          {(page > 1 || data.has_next) && (
            <div style={{ display: "flex", gap: 8, marginTop: 20 }}>
              <Button variant="secondary" disabled={page === 1} onClick={() => setPage(page - 1)}>← Previous</Button>
              <Button variant="secondary" disabled={!data.has_next} onClick={() => setPage(page + 1)}>Next →</Button>
            </div>
          )}
        </>
      )}
    </Page>
  );
}
