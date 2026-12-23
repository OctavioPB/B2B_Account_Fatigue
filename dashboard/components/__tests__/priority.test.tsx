import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import PriorityPage from "@/app/priority/page";
import { ProposalCard } from "@/components/ProposalCard";
import { demoProposals } from "@/lib/demo/agents";
import { demoPriority, demoTest } from "@/lib/demo/priority";
import { useAuthStore } from "@/lib/store/auth";
import type { Role } from "@/lib/types";

vi.mock("next/navigation", () => ({ usePathname: () => "/priority", useRouter: () => ({ push: vi.fn() }) }));

const wrap = (node: React.ReactNode) => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{node}</QueryClientProvider>);
const stub = (answers: { priority?: [number, unknown]; test?: [number, unknown] }) => {
  const mock = vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method && init.method !== "GET") return new Response(null, { status: 204 });
    const [status, body] = (url.endsWith("/priority") ? answers.priority : answers.test) ?? [200, null];
    return new Response(JSON.stringify(body), { status });
  });
  vi.stubGlobal("fetch", mock);
  return mock;
};
const as = (role: Role) => useAuthStore.setState({ token: "t", isDemo: false, role });

beforeEach(() => as("seller"));
afterEach(() => vi.unstubAllGlobals());

describe("priority", () => {
  it("the sample lines add up", () => {
    for (const i of demoPriority().items.filter((x) => x.net_value !== null)) expect(i.gain! - i.time_cost! - i.fatigue_cost!).toBeCloseTo(i.net_value!);
    const used = demoPriority().items.filter((x) => x.status === "THIS_WEEK").reduce((sum, x) => sum + x.hours!, 0);
    expect(used + demoPriority().hours_used).toBeLessThanOrEqual(demoPriority().weekly_hours);
  });

  it("shows each part, what to leave alone and what is missing", async () => {
    stub({ priority: [200, demoPriority()] });
    wrap(<PriorityPage />);
    const row = within(await screen.findByRole("table", { name: "Accounts by expected value" })).getByText("acme.com").closest("tr")!;
    for (const part of ["$120,000", "$19,440", "−$225", "$19,215", "assumed"]) expect(row).toHaveTextContent(part);
    const leave = screen.getByRole("table", { name: "Accounts to leave alone" });
    expect(leave).toHaveTextContent("Contact would cost more than it helps");
    expect(leave).toHaveTextContent("Paused, because contact was too frequent");
    expect(screen.getByRole("table", { name: "Accounts without a rank" })).toHaveTextContent("no amount");
    expect(screen.getByRole("table", { name: "Measured effects" })).toHaveTextContent("No estimate: too few accounts");
  });

  it("an empty list and an error say so", async () => {
    stub({ priority: [200, { ...demoPriority(), items: [], effects: [] }] });
    const { unmount } = wrap(<PriorityPage />);
    expect(await screen.findByText("No account needs the team's time now")).toBeInTheDocument();
    unmount();
    stub({ priority: [500, {}] });
    wrap(<PriorityPage />);
    expect(await screen.findByText("The priority list could not be loaded")).toBeInTheDocument();
  });
});

describe("test of an action", () => {
  it("an admin starts one", async () => {
    as("admin");
    const mock = stub({ priority: [200, demoPriority()], test: [200, null] });
    wrap(<PriorityPage />);
    fireEvent.change(await screen.findByLabelText("Name"), { target: { value: "Wait" } });
    fireEvent.change(screen.getByLabelText("Actions to compare"), { target: { value: "3" } });
    fireEvent.click(screen.getByText("Start test"));
    await waitFor(() => expect(mock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(true));
    const [, init] = mock.mock.calls.find(([, i]) => i?.method === "POST")!;
    expect(JSON.parse(String(init?.body))).toEqual({ name: "Wait", rule_action: "ACCELERATE", alternative: "PRICING_TRIGGER", measure: "RESPONDED", effect: 0.1 });
  });

  it("shows the state, and ends only after a second click", async () => {
    as("admin");
    const mock = stub({ priority: [200, demoPriority()], test: [200, demoTest()] });
    wrap(<PriorityPage />);
    expect(await screen.findByText("No clear difference yet")).toBeInTheDocument();
    expect(screen.getByText(/204 of 1180 accounts needed/)).toBeInTheDocument();
    fireEvent.click(screen.getByText("End test"));
    expect(mock.mock.calls.some(([, i]) => i?.method === "DELETE")).toBe(false);
    fireEvent.click(screen.getByText("End it"));
    await waitFor(() => expect(mock.mock.calls.some(([, i]) => i?.method === "DELETE")).toBe(true));
  });

  it("a stopped test says why, and a seller cannot start one", async () => {
    const test = demoTest();
    stub({ priority: [200, demoPriority()], test: [200, { ...test, ended_at: test.started_at, result: { ...test.result, status: "MORE_OPT_OUTS", ended_because: "MORE_OPT_OUTS" } }] });
    wrap(<PriorityPage />);
    expect(await screen.findByText(/harmoni ended it/)).toBeInTheDocument();
    expect(screen.queryByText("Start test")).toBeNull();
  });

  it("says when tests are off", async () => {
    stub({ priority: [200, demoPriority()], test: [503, {}] });
    wrap(<PriorityPage />);
    expect(await screen.findByText("Tests are not enabled for this installation")).toBeInTheDocument();
  });
});

describe("playbook proposal", () => {
  const proposal = demoProposals(false).find((p) => p.kind === "PLAYBOOK_CHANGE")!;

  it.each([["seller", false], ["revops", true]] as [Role, boolean][])("%s", (role, canApprove) => {
    as(role);
    wrap(<ProposalCard proposal={proposal} onChange={() => undefined} />);
    expect(screen.getByText(/High churn risk starts at/)).toHaveTextContent("0.55 instead of 0.5. Executives are asked later.");
    expect(screen.queryByText("Approve and save a new version") !== null).toBe(canApprove);
    expect(screen.queryByText("Edit")).toBeNull();
  });
});
