import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ReportPage from "@/app/report/page";
import { ActionResponsePanel } from "@/components/ActionResponsePanel";
import { demoGapReport } from "@/lib/demo/report";
import { useAuthStore } from "@/lib/store/auth";
import type { NextBestAction } from "@/lib/types";

vi.mock("next/navigation", () => ({
  usePathname: () => "/report",
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}));

const action = (overrides: Partial<NextBestAction> = {}): NextBestAction => ({
  id: "a1", account_domain: "acme.com", action_type: "NURTURE", priority: 7, rationale: "r", fatigue_score: null,
  intent_score: null, churn_probability: null, is_active: true, expires_at: null, created_at: "", ...overrides,
});

const stub = (status: number, body?: unknown) => {
  const mock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(async () => new Response(body === undefined ? null : JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", mock);
  return mock;
};
const sent = (mock: ReturnType<typeof stub>) => mock.mock.calls.map(([, init]) => JSON.parse(String(init?.body)));

const showReport = () =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ReportPage />
    </QueryClientProvider>,
  );

beforeEach(() => useAuthStore.setState({ token: "t", isDemo: false, role: "seller" }));
afterEach(() => vi.unstubAllGlobals());

describe("responses to actions", () => {
  it("a rejection needs a reason", async () => {
    const mock = stub(204);
    const onChange = vi.fn();
    render(<ActionResponsePanel action={action()} onChange={onChange} />);
    fireEvent.click(screen.getByText("Reject"));
    expect(screen.getByText("Confirm")).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "ALREADY_DONE" } });
    fireEvent.click(screen.getByText("Confirm"));
    await waitFor(() => expect(onChange).toHaveBeenCalled());
    expect(sent(mock)).toEqual([{ event_type: "SHOWN" }, { event_type: "REJECTED", reason: "ALREADY_DONE" }]);
  });

  it("a pause cannot be changed and continues after a rejection", () => {
    stub(204);
    const response = { event_type: "REJECTED", reason: "DISAGREE", changed_to: null, actor: "Ana", created_at: "2026-12-03T12:00:00Z" } as const;
    render(<ActionResponsePanel action={action({ action_type: "COOLDOWN", response })} onChange={vi.fn()} />);
    expect(screen.queryByText("Change")).toBeNull();
    expect(screen.getByText(/Rejected: I disagree, by Ana/)).toBeInTheDocument();
    expect(screen.getByText(/pause continues/)).toBeInTheDocument();
  });

  it("viewers see no controls", () => {
    stub(204);
    useAuthStore.setState({ role: "viewer" });
    render(<ActionResponsePanel action={action()} onChange={vi.fn()} />);
    expect(screen.queryByText("Accept")).toBeNull();
  });

  it("a failed response is reported", async () => {
    stub(409, { detail: "This action is no longer current" });
    render(<ActionResponsePanel action={action()} onChange={vi.fn()} />);
    fireEvent.click(screen.getByText("Accept"));
    expect(await screen.findByRole("alert")).toHaveTextContent("no longer current");
  });

  it("the demo sends nothing", async () => {
    const mock = stub(204);
    useAuthStore.setState({ isDemo: true });
    render(<ActionResponsePanel action={action()} onChange={vi.fn()} />);
    fireEvent.click(screen.getByText("Accept"));
    expect(await screen.findByText(/Accepted, by you/)).toBeInTheDocument();
    expect(mock).not.toHaveBeenCalled();
  });
});

describe("coordination gap report", () => {
  it("states coverage and that it proves no cause", async () => {
    stub(200, demoGapReport());
    showReport();
    expect(await screen.findByText("Association, not proof of cause")).toBeInTheDocument();
    expect(screen.getByText("1912 contacts with 41 of 48 accounts")).toBeInTheDocument();
  });

  it("does not give a number for a few deals", async () => {
    const report = demoGapReport();
    report.contact_volume.lost_or_quiet = { deals: 2, median_contacts_per_week: null };
    stub(200, report);
    showReport();
    expect(await screen.findByText("Too few deals")).toBeInTheDocument();
  });

  it("explains an empty history", async () => {
    const report = demoGapReport();
    report.coverage.contacts = 0;
    stub(200, report);
    showReport();
    expect(await screen.findByText("There is no contact history yet")).toBeInTheDocument();
  });

  it("shows no sample when the service fails", async () => {
    stub(500, {});
    showReport();
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be loaded");
    expect(document.body.textContent).not.toMatch(/nexbank|medcore/);
  });
});
