import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AccountBrief } from "@/components/AccountBrief";
import { AgentPanel } from "@/components/AgentPanel";
import { demoAgentSettings, demoBrief } from "@/lib/demo/agents";
import { useAuthStore } from "@/lib/store/auth";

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
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.change(screen.getByLabelText(/Monthly budget/), { target: { value: "35.5" } });
    fireEvent.click(screen.getByText("Save agent settings"));
    expect(await screen.findByText("Saved")).toBeInTheDocument();
    const sent = mock.mock.calls.find(([, init]) => init?.method === "PUT")?.[1]?.body as string;
    expect(JSON.parse(sent)).toEqual({ is_enabled: true, monthly_budget_usd: 35.5 });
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
