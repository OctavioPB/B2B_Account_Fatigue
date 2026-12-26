"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { CommandMenu } from "@/components/CommandMenu";
import { NAV_GROUPS, isAt } from "@/lib/navigation";
import { useAuthStore } from "@/lib/store/auth";

export function Nav() {
  const pathname = usePathname();
  const router = useRouter();
  const logout = useAuthStore((s) => s.logout);
  const [isMenuOpen, setMenuOpen] = useState(false);
  const [isSearching, setSearching] = useState(false);
  const current = NAV_GROUPS.find((g) => g.pages.some((p) => isAt(pathname, p.href)));

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setSearching(true);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  function signOut() {
    logout();
    router.push("/login");
  }

  return (
    <header className="no-print">
      <a className="ui-skip" href="#content">Skip to the content</a>
      <div className="ui-nav">
        <div className="ui-nav-bar">
          <Link className="ui-logo" href="/today" aria-label="harmoni, start page">h<em>armoni</em></Link>
          <button type="button" className="ui-nav-btn ui-outline ui-menu-btn" aria-expanded={isMenuOpen} aria-controls="main-menu" onClick={() => setMenuOpen(!isMenuOpen)}>
            Menu
          </button>
          <nav id="main-menu" className="ui-links" aria-label="Main" data-open={isMenuOpen}>
            {NAV_GROUPS.map((g) => (
              <Link key={g.label} href={g.pages[0].href} aria-current={g === current ? "true" : undefined}>{g.label}</Link>
            ))}
            <button type="button" className="ui-nav-btn ui-outline ui-push" onClick={() => setSearching(true)}>
              Search<span className="ui-kbd" aria-hidden>Ctrl K</span>
            </button>
            <button type="button" className="ui-nav-btn" onClick={signOut}>Sign out</button>
          </nav>
        </div>
      </div>
      {current && current.pages.length > 1 && (
        <nav className="ui-subnav" aria-label={current.label}>
          {current.pages.map((p) => (
            <Link key={p.href} href={p.href} aria-current={isAt(pathname, p.href) ? "page" : undefined}>{p.label}</Link>
          ))}
        </nav>
      )}
      {isSearching && <CommandMenu onClose={() => setSearching(false)} />}
    </header>
  );
}
