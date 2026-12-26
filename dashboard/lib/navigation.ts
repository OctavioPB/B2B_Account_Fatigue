import type { Route } from "next";

export interface NavPage {
  href: Route;
  label: string;
}

/** The menu shows the groups. The pages of the current group appear below it. */
export const NAV_GROUPS: { label: string; pages: [NavPage, ...NavPage[]] }[] = [
  {
    label: "Today",
    pages: [
      { href: "/today", label: "Decisions" },
      { href: "/approvals", label: "Approvals" },
      { href: "/priority", label: "Priority" },
    ],
  },
  {
    label: "Accounts",
    pages: [
      { href: "/accounts", label: "All accounts" },
      { href: "/dashboard", label: "Portfolio" },
    ],
  },
  { label: "Rules", pages: [{ href: "/governor", label: "Governor" }] },
  {
    label: "Results",
    pages: [
      { href: "/report", label: "Report" },
      { href: "/value", label: "Value" },
    ],
  },
  {
    label: "Settings",
    pages: [
      { href: "/settings", label: "Workspace" },
      { href: "/setup", label: "Setup" },
    ],
  },
  { label: "Help", pages: [{ href: "/info", label: "About harmoni" }] },
];

export const isAt = (pathname: string, href: string) => pathname === href || pathname.startsWith(`${href}/`);
