"use client";

import type { Route } from "next";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { useAccountList } from "@/lib/hooks/useAccounts";
import { NAV_GROUPS } from "@/lib/navigation";

const MOST_ACCOUNTS = 200; // the most the API returns at once
const SHOWN = 8;

/** Finds a page or an account by name. */
export function CommandMenu({ onClose }: { onClose: () => void }) {
  const router = useRouter();
  const input = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState("");
  const [picked, setPicked] = useState(0);
  const { data } = useAccountList(1, MOST_ACCOUNTS);

  // The focus returns to where it was when the menu closes
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    input.current?.focus();
    return () => before?.focus();
  }, []);

  const options = [
    ...NAV_GROUPS.flatMap((g) => g.pages.map((p) => ({ href: p.href, label: p.label, detail: g.label }))),
    ...(data?.items ?? []).map((a) => ({
      href: `/accounts/${encodeURIComponent(a.domain)}` as Route,
      label: a.display_name ?? a.domain,
      detail: a.domain,
    })),
  ]
    .filter((o) => `${o.label} ${o.detail}`.toLowerCase().includes(query.trim().toLowerCase()))
    .slice(0, SHOWN);

  function open(href?: Route) {
    if (!href) return;
    onClose();
    router.push(href);
  }

  function onKeyDown(e: React.KeyboardEvent) {
    if (e.key === "Escape") onClose();
    else if (e.key === "Enter") open(options[picked]?.href);
    else if (e.key === "ArrowDown") setPicked(Math.min(options.length - 1, picked + 1));
    else if (e.key === "ArrowUp") setPicked(Math.max(0, picked - 1));
    // The field is the only stop, so the focus stays inside
    else if (e.key !== "Tab") return;
    e.preventDefault();
  }

  return (
    <div className="ui-dialog-back" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="ui-dialog" role="dialog" aria-modal="true" aria-label="Search">
        <input
          ref={input}
          role="combobox"
          aria-label="Search pages and accounts"
          aria-expanded="true"
          aria-controls="search-options"
          aria-activedescendant={options[picked] ? `option-${picked}` : undefined}
          placeholder="Find a page or an account"
          value={query}
          onChange={(e) => {
            setQuery(e.target.value);
            setPicked(0);
          }}
          onKeyDown={onKeyDown}
        />
        <ul id="search-options" className="ui-options" role="listbox" aria-label="Results">
          {options.map((o, i) => (
            <li key={o.href} id={`option-${i}`} role="option" aria-selected={i === picked} onPointerMove={() => setPicked(i)} onClick={() => open(o.href)}>
              <span>{o.label}</span>
              <span style={{ color: "var(--mid)" }}>{o.detail}</span>
            </li>
          ))}
        </ul>
        {options.length === 0 && <p role="status" style={{ margin: 0, padding: "0 20px 18px", color: "var(--mid)" }}>Nothing matches</p>}
      </div>
    </div>
  );
}
