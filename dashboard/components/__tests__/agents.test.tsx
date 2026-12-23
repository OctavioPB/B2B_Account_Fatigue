import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AccountBrief } from "@/components/AccountBrief";
import { AgentPanel } from "@/components/AgentPanel";
import { AgentWork } from "@/components/AgentWork";
import { ContentPanel } from "@/components/ContentPanel";
import ApprovalsPage from "@/app/approvals/page";
import { demoAgentSettings, demoBrief, demoContent, demoCoverage, demoDataCheck, demoProposals, demoReview } from "@/lib/demo/agents";
import { useAuthStore } from "@/lib/store/auth";

vi.mock("next/navigation", () => ({ usePathname: () => "/approvals", useRouter: () => ({ push: vi.fn() }) }));

type Reply = { status: number; body?: unknown };

function serve(reply: (url: string, init?: RequestInit) => Reply) {
  const mock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(async (url, init) => {
    const { status, body } = reply(url, init);
    return new Response(body === undefined ? null : JSON.stringify(body), { status });
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

const show = (page: React.ReactNode) =>
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{page}</QueryClientProvider>);

const empty = { ...demoBrief(), state: null, run_id: null, created_at: null, model: null, brief: null, evidence: [] };

beforeEach(() => useAuthStore.setState({ token: "t", isDemo: false, role: "seller" }));
afterEach(() => vi.unstubAllGlobals());

describe("account brief", () => {
  it("links every claim to evidence on the page", async () => {
    serve(() => ({ status: 200, body: demoBrief() }));
    const { container } = show(<AccountBrief domain="acme.com" />);
    const links = await screen.findAllByLabelText(/^Evidence \d+$/);
    expect(links.length).toBeGreaterThan(5);
    for (const link of links) expect(container.querySelector(link.getAttribute("href") ?? "")).not.toBeNull();
  });

  it("requests a brief and shows that it is being written", async () => {
    let isRequested = false;
    const mock = serve((_, init) => {
      if (init?.method === "POST") {
        isRequested = true;
        return { status: 202, body: { run_id: "r" } };
      }
      return { status: 200, body: { ...empty, state: isRequested ? "queued" : null } };
    });
    show(<AccountBrief domain="acme.com" />);
    fireEvent.click(await screen.findByText("Write a brief"));
    expect(await screen.findByText("The brief is being written.")).toBeInTheDocument();
    expect(screen.getByText("Write a brief")).toBeDisabled();
    expect(mock.mock.calls.some(([url]) => url.endsWith("/accounts/acme.com/brief"))).toBe(true);
  });

  it("sends a reason when the brief did not help", async () => {
    const mock = serve((_, init) => (init?.method === "POST" ? { status: 204 } : { status: 200, body: demoBrief() }));
    show(<AccountBrief domain="acme.com" />);
    fireEvent.click(await screen.findByText("No"));
    fireEvent.change(screen.getByLabelText("What was the problem?"), { target: { value: "WRONG" } });
    expect(await screen.findByText(/You answered: not useful/)).toBeInTheDocument();
    const sent = mock.mock.calls.find(([, init]) => init?.method === "POST")?.[1]?.body as string;
    expect(JSON.parse(sent)).toEqual({ is_useful: false, reason: "WRONG" });
  });

  it("explains a failure and little evidence", async () => {
    serve(() => ({ status: 200, body: { ...empty, state: "failed", error_code: "BUDGET" } }));
    const { unmount } = show(<AccountBrief domain="acme.com" />);
    expect(await screen.findByText(/monthly budget is used up/)).toBeInTheDocument();
    unmount();
    const little = { status: "insufficient_evidence", changes: [], importance: [], questions: ["Who decides?"] };
    serve(() => ({ status: 200, body: { ...empty, state: "completed", brief: little } }));
    show(<AccountBrief domain="acme.com" />);
    expect(await screen.findByText("There is not enough evidence for a brief")).toBeInTheDocument();
    expect(screen.getByText("Written without a model")).toBeInTheDocument();
  });

  it("is not shown when agents are off", async () => {
    const mock = serve(() => ({ status: 200, body: { ...empty, is_enabled: false } }));
    const { container } = show(<AccountBrief domain="acme.com" />);
    await waitFor(() => expect(mock).toHaveBeenCalled());
    await waitFor(() => expect(container).toBeEmptyDOMElement());
  });

  it("does not offer a request to viewers", async () => {
    useAuthStore.setState({ role: "viewer" });
    serve(() => ({ status: 200, body: demoBrief() }));
    show(<AccountBrief domain="acme.com" />);
    await screen.findByText("Why it matters");
    expect(screen.queryByText("Write a new brief")).toBeNull();
  });
});

describe("agent settings", () => {
  it("saves the switch and the budget", async () => {
    const off = { ...demoAgentSettings(), is_enabled: false, spent_usd: 1.5, completed: 60, average_cost_usd: 0.025 };
    const mock = serve((_, init) => (init?.method === "PUT" ? { status: 204 } : { status: 200, body: off }));
    show(<AgentPanel />);
    expect(await screen.findByText("This month: $1.50 used, 60 briefs, $0.03 on average")).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText(/Allow agents/));
    fireEvent.change(screen.getByLabelText("CRM task"), { target: { value: "2" } });
    expect(screen.getByLabelText("Email draft").children).toHaveLength(2);
    fireEvent.change(screen.getByLabelText(/Monthly budget/), { target: { value: "35.5" } });
    fireEvent.click(screen.getByText("Save agent settings"));
    expect(await screen.findByText("Saved")).toBeInTheDocument();
    const sent = mock.mock.calls.find(([, init]) => init?.method === "PUT")?.[1]?.body as string;
    expect(JSON.parse(sent)).toEqual({
      is_enabled: true,
      monthly_budget_usd: 35.5,
      levels: { ...off.levels, CRM_TASK: 2 },
      auto_deal_review: false,
    });
  });

  it("hides the brief when the installation has no agents", async () => {
    const mock = serve(() => ({ status: 503 }));
    const { container } = show(<AccountBrief domain="acme.com" />);
    await waitFor(() => expect(mock).toHaveBeenCalled());
    await waitFor(() => expect(container).toBeEmptyDOMElement());
  });

  it("says when the installation has no agents", async () => {
    serve(() => ({ status: 503 }));
    show(<AgentPanel />);
    expect(await screen.findByText("Agent workflows are not enabled for this installation")).toBeInTheDocument();
  });
});

const sentBody = (mock: ReturnType<typeof serve>, path: string) => {
  const call = mock.mock.calls.find(([url, init]) => url.endsWith(path) && init?.method !== "GET");
  return call && JSON.parse(call[1]?.body as string);
};

describe("prepared work", () => {
  it("shows both sides of every explanation, and links to evidence", async () => {
    serve(() => ({ status: 200, body: demoReview() }));
    const { container } = show(<AgentWork domain="acme.com" />);
    expect(await screen.findAllByText("Against")).toHaveLength(2);
    expect(screen.getByText("Nothing found")).toBeInTheDocument();
    expect(screen.getAllByText("Most likely")).toHaveLength(1);
    for (const link of screen.getAllByLabelText(/^Evidence \d+$/)) expect(container.querySelector(link.getAttribute("href") ?? "")).not.toBeNull();
  });

  it("asks for a loss reason only when the deal is lost", async () => {
    const mock = serve((_, init) => (init?.method === "POST" ? { status: 204 } : { status: 200, body: demoReview() }));
    show(<AgentWork domain="acme.com" />);
    fireEvent.change(await screen.findByLabelText("Main cause"), { target: { value: "SPONSOR_SILENT" } });
    fireEvent.change(screen.getByLabelText("Decision"), { target: { value: "PAUSE" } });
    expect(screen.queryByLabelText("Loss reason")).toBeNull();
    fireEvent.change(screen.getByLabelText("Decision"), { target: { value: "CLOSE_LOST" } });
    expect(screen.getByText("Save the decision")).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Loss reason"), { target: { value: "NO_BUDGET" } });
    fireEvent.click(screen.getByText("Save the decision"));
    await waitFor(() => expect(sentBody(mock, "/conclusion")).toEqual({ decision: "CLOSE_LOST", cause: "SPONSOR_SILENT", loss_reason: "NO_BUDGET" }));
  });

  it("shows committee gaps by role, and what an admin did not allow", async () => {
    serve((url) => {
      if (url.endsWith("committee-coverage")) return { status: 200, body: demoCoverage() };
      if (url.endsWith("re-engagement")) return { status: 200, body: { ...demoReview(), is_enabled: false, state: null, output: null } };
      return { status: 200, body: demoReview() };
    });
    show(<AgentWork domain="acme.com" />);
    fireEvent.click(await screen.findByText("Committee"));
    expect(await screen.findByText("procurement")).toBeInTheDocument();
    expect(screen.getByText("Open the approvals")).toHaveAttribute("href", "/approvals");
    fireEvent.click(screen.getByText("Email draft"));
    expect(await screen.findByText("An admin has not allowed new ones in Settings.")).toBeInTheDocument();
    expect(screen.queryByText("Write an email draft")).toBeNull();
  });
});

describe("approvals", () => {
  const [task, draft] = demoProposals(false);

  it("approves exactly the content on the screen", async () => {
    const mock = serve((_, init) => (init?.method === "POST" ? { status: 200, body: { state: "approved" } } : { status: 200, body: [task] }));
    show(<ApprovalsPage />);
    fireEvent.click(await screen.findByText("Approve and create the task"));
    await waitFor(() => expect(sentBody(mock, "/s1/approve")).toEqual({ content_hash: "sample" }));
  });

  it("cannot be approved while someone edits it", async () => {
    const mock = serve((_, init) => (init?.method === "PUT" ? { status: 200, body: { content_hash: "x" } } : { status: 200, body: [draft] }));
    show(<ApprovalsPage />);
    fireEvent.click(await screen.findByText("Edit"));
    expect(screen.queryByText("Approve to send")).toBeNull();
    fireEvent.change(screen.getByLabelText("Subject"), { target: { value: "Hello" } });
    fireEvent.click(screen.getByText("Save the text"));
    expect(await screen.findByText("Approve to send")).toBeInTheDocument();
    expect(sentBody(mock, "/s2")).toMatchObject({ content_hash: "sample", changes: { subject: "Hello" } });
  });

  it("rejects with a reason, and explains a refusal", async () => {
    const mock = serve((_, init) => (init?.method === "POST" ? { status: 409, body: { detail: "Someone changed this proposal. Read it again" } } : { status: 200, body: [task] }));
    show(<ApprovalsPage />);
    fireEvent.click(await screen.findByText("Reject"));
    fireEvent.change(screen.getByLabelText("Why?"), { target: { value: "WRONG_DATA" } });
    expect(await screen.findByText("Someone changed this proposal. Read it again")).toBeInTheDocument();
    expect(sentBody(mock, "/s1/reject")).toEqual({ content_hash: "sample", reason: "WRONG_DATA" });
  });

  it("only the person who approved an email can mark it as sent", async () => {
    const approved = { ...draft, state: "approved", decided_by: "Ana", result: { send_before: new Date().toISOString(), warning: "Weekly limit reached" } };
    serve(() => ({ status: 200, body: [{ ...approved, is_mine: true }] }));
    const { unmount } = show(<ApprovalsPage />);
    expect(await screen.findByText("I sent it")).toBeInTheDocument();
    expect(screen.getByText("Weekly limit reached")).toBeInTheDocument();
    unmount();
    serve(() => ({ status: 200, body: [approved] }));
    show(<ApprovalsPage />);
    expect(await screen.findByText("Ana is sending it.")).toBeInTheDocument();
    expect(screen.queryByText("I sent it")).toBeNull();
  });

  it("viewers read, and only admins correct data", async () => {
    useAuthStore.setState({ role: "viewer" });
    const fix = { ...task, id: "s9", kind: "DATA_FIX", content: { fix: "IMPORT_AGAIN", object_types: ["calls"] }, editable: [] };
    serve(() => ({ status: 200, body: [task, fix] }));
    const { unmount } = show(<ApprovalsPage />);
    await screen.findByText("Data correction");
    expect(screen.queryByText("Reject")).toBeNull();
    unmount();
    useAuthStore.setState({ role: "seller" });
    show(<ApprovalsPage />);
    await screen.findByText("Data correction");
    expect(screen.getAllByText("Reject")).toHaveLength(1);
  });

  it("shows decisions and an empty inbox", async () => {
    serve((url) => ({ status: 200, body: url.includes("history") ? demoProposals(true) : [] }));
    show(<ApprovalsPage />);
    expect(await screen.findByText("Nothing is waiting for a decision")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Decided"));
    expect(await screen.findByText("The data is wrong")).toBeInTheDocument();
  });
});

describe("data sources and approved content", () => {
  it("explains a finding", async () => {
    const check = { ...demoDataCheck(), output: { status: "problems", findings: [{ code: "STOPPED", source: "web", fix: "CHECK_SOURCE", evidence: [] }] } };
    serve((url) => ({ status: 200, body: url.endsWith("data-quality") ? check : demoAgentSettings() }));
    show(<AgentPanel />);
    expect(await screen.findByText("Signals stopped")).toBeInTheDocument();
    expect(screen.getByText(/Check that this source still sends events/)).toBeInTheDocument();
  });

  it("adds and removes content", async () => {
    const mock = serve((_, init) => (init?.method === "GET" ? { status: 200, body: demoContent() } : init?.method === "DELETE" ? { status: 204 } : { status: 201, body: { id: "c2" } }));
    show(<ContentPanel />);
    fireEvent.change(await screen.findByLabelText("Title"), { target: { value: "Prices" } });
    fireEvent.change(screen.getByLabelText("Text"), { target: { value: "The price depends on the number of users." } });
    fireEvent.click(screen.getByLabelText("finance"));
    fireEvent.click(screen.getByText("Add content"));
    await waitFor(() => expect(sentBody(mock, "/agents/content")).toEqual({ title: "Prices", body: "The price depends on the number of users.", departments: ["finance"] }));
    fireEvent.click(screen.getByLabelText("Remove Security overview"));
    await waitFor(() => expect(mock.mock.calls.some(([url, init]) => url.endsWith("/c1") && init?.method === "DELETE")).toBe(true));
  });
});
