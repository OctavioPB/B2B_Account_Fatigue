import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ConnectAgentPage from "@/app/connect-agent/page";
import ValuePage from "@/app/value/page";
import { ComparisonPanel } from "@/components/ComparisonPanel";
import { MessagesPanel } from "@/components/MessagesPanel";
import { demoMessages, demoRecords, demoSlack, demoValue } from "@/lib/demo/value";
import { useAuthStore } from "@/lib/store/auth";

vi.mock("next/navigation", () => ({
  usePathname: () => "/value",
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams("request=signed"),
}));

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

beforeEach(() => useAuthStore.setState({ token: "t", isDemo: false, role: "admin" }));
afterEach(() => vi.unstubAllGlobals());

describe("value ledger", () => {
  it("opens the records behind a figure", async () => {
    const mock = serve((url) => ({ status: 200, body: url.endsWith("/held_back") ? demoRecords() : demoValue() }));
    show(<ValuePage />);
    fireEvent.click(await screen.findByLabelText("74 Held back: show records"));
    expect(await screen.findByText("northwind.example")).toBeInTheDocument();
    expect(mock.mock.calls.some(([url]) => /value\/\d{4}-\d{2}\/held_back$/.test(url))).toBe(true);
  });

  it("does not claim a difference when the interval includes zero", async () => {
    serve(() => ({ status: 200, body: demoValue() }));
    show(<ValuePage />);
    expect(await screen.findAllByText("no clear difference")).toHaveLength(3);
    expect(screen.getByText("+3.2 (95% interval: −9.7 to +16.0)")).toBeInTheDocument();
    expect(screen.getByText("Association, not proof of cause")).toBeInTheDocument();
  });

  it("says that nothing can be claimed without a comparison", async () => {
    serve(() => ({ status: 200, body: { ...demoValue(), comparison: null } }));
    show(<ValuePage />);
    expect(await screen.findByText(/cannot say what harmoni caused/)).toBeInTheDocument();
  });

  it("shows no result for small groups", async () => {
    const report = demoValue();
    serve(() => ({ status: 200, body: { ...report, comparison: { ...report.comparison, metrics: [], contacts_per_week: null } } }));
    show(<ValuePage />);
    expect(await screen.findByText("Too few accounts for a result")).toBeInTheDocument();
  });
});

describe("messages", () => {
  const reply = (settings = demoMessages()) => (url: string, init?: RequestInit): Reply =>
    init?.method === "PUT" ? { status: 204 } : { status: 200, body: url.endsWith("/slack") ? demoSlack() : url.endsWith("/users") ? [] : settings };

  it("saves the choices", async () => {
    const mock = serve(reply());
    show(<MessagesPanel />);
    fireEvent.click(await screen.findByLabelText(/Tasks in HubSpot/));
    fireEvent.click(screen.getByText("Save messages"));
    expect(await screen.findByText("Saved")).toBeInTheDocument();
    const sent = mock.mock.calls.find(([, init]) => init?.method === "PUT")?.[1]?.body as string;
    expect(JSON.parse(sent)).toMatchObject({ hubspot_tasks: true, slack_alerts: true, slack_channel: "C0123456789" });
  });

  it("explains a missing HubSpot permission", async () => {
    serve(reply({ ...demoMessages(), hubspot_can_write_state: false, hubspot_state: false }));
    show(<MessagesPanel />);
    expect(await screen.findByLabelText(/Outreach status in HubSpot/)).toBeDisabled();
    expect(screen.getByText(/Reconnect HubSpot in the section above/)).toBeInTheDocument();
  });
});

describe("comparison", () => {
  it("cannot start after limits are enforced", async () => {
    serve(() => ({ status: 200, body: null }));
    show(<ComparisonPanel mode="enforce" />);
    expect(await screen.findByText(/must start before limits are enforced/)).toBeInTheDocument();
    expect(screen.queryByText("Start comparison")).toBeNull();
  });

  it("starts with the chosen share", async () => {
    const mock = serve((_, init) => (init?.method === "POST" ? { status: 204 } : { status: 200, body: null }));
    show(<ComparisonPanel mode="observe" />);
    fireEvent.change(await screen.findByLabelText("Accounts without limits"), { target: { value: "0.3" } });
    fireEvent.click(screen.getByText("Start comparison"));
    await waitFor(() => expect(mock.mock.calls.some(([, init]) => init?.body === '{"name":"Pilot","control_share":0.3}')).toBe(true));
  });
});

describe("agent approval", () => {
  const asked = { client_name: "Research agent", redirect_host: "localhost", permissions: ["Reserve contacts"] };

  it("shows who asks and sends the answer back", async () => {
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });
    const mock = serve((_, init) => ({ status: 200, body: init?.method === "POST" ? { redirect_url: "http://localhost:9/cb?code=1" } : asked }));
    show(<ConnectAgentPage />);
    expect(await screen.findByText("“Research agent”")).toBeInTheDocument();
    expect(screen.getByText(/is not verified/)).toBeInTheDocument();
    fireEvent.click(screen.getByText("Allow"));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("http://localhost:9/cb?code=1"));
    const sent = JSON.parse(mock.mock.calls.find(([, init]) => init?.method === "POST")?.[1]?.body as string);
    expect(sent).toEqual({ request: "signed", approve: true, channels: ["EMAIL"], daily_limit: 50 });
  });

  it("needs a session", () => {
    useAuthStore.setState({ token: null });
    show(<ConnectAgentPage />);
    expect(screen.getByText("Sign in →")).toHaveAttribute("href", "/login?next=%2Fconnect-agent%3Frequest%3Dsigned");
  });
});
