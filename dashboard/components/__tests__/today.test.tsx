import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AccountDetailPage from "@/app/accounts/[domain]/page";
import TodayPage from "@/app/today/page";
import { demoProposals } from "@/lib/demo/agents";
import { DEMO_ACCOUNT_LIST, demoSummary } from "@/lib/demo/data";
import { buildInbox, nextOpen, toActionItem } from "@/lib/inbox";
import { useAuthStore } from "@/lib/store/auth";
import type { AccountListItem, AccountSummary } from "@/lib/types";

const push = vi.hoisted(() => vi.fn());
vi.mock("next/navigation", () => ({
  useParams: () => ({ domain: "acme.com" }),
  usePathname: () => "/today",
  useRouter: () => ({ push }),
}));

type Answers = { accounts?: [number, unknown]; proposals?: [number, unknown]; summary?: (domain: string) => AccountSummary; post?: number };

function serve({ accounts = [200, list(two)], proposals = [200, []], summary = demoSummary, post = 204 }: Answers = {}) {
  const mock = vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === "POST") return new Response(post === 204 ? null : JSON.stringify({ detail: "This action is no longer current" }), { status: post });
    const domain = /accounts\/([^/?]+)/.exec(url)?.[1];
    const [status, body] = url.includes("/proposals") ? proposals : url.includes("/timeline") ? [200, []] : domain ? [200, summary(domain)] : accounts;
    return new Response(JSON.stringify(body), { status });
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}
const show = (node: React.ReactNode = <TodayPage />) =>
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{node}</QueryClientProvider>);

const demo = (domain: string) => DEMO_ACCOUNT_LIST.items.find((a) => a.domain === domain)!;
const list = (items: AccountListItem[], extra = {}) => ({ items, total: items.length, page: 1, page_size: 200, has_next: false, ...extra });
const two = [demo("initech.com"), demo("quantum-labs.io")];
const names = () => within(screen.getByRole("region", { name: "Decisions" })).getAllByRole("listitem").map((li) => li.querySelector("strong")!.textContent);
const events = (mock: ReturnType<typeof serve>) =>
  mock.mock.calls.filter(([url, init]) => init?.method === "POST" && url.includes("/actions/")).map(([, init]) => JSON.parse(String(init?.body)));

beforeEach(() => useAuthStore.setState({ token: "t", isDemo: false, role: "seller" }));
afterEach(() => {
  vi.unstubAllGlobals();
  push.mockClear();
});

describe("order of the inbox", () => {
  it("puts pauses first, then prepared work, then the rest", () => {
    const items = buildInbox(two, demoProposals(false), {});
    expect(items.map((i) => i.key)).toEqual(["quantum-labs.io:COOLDOWN", "s1", "s2", "s4", "initech.com:RE_ENGAGE"]);
  });

  it("leaves out what someone answered, and accounts without a recommendation", () => {
    expect(buildInbox([{ ...two[0]!, action_response: "ACCEPTED" }, { ...two[1]!, action_type: null }], [], {})).toEqual([]);
  });

  it("goes to the next open item and wraps around", () => {
    const items = buildInbox(two, [], {});
    const [first, last] = items;
    expect(nextOpen(items, last!.key, {})).toBe(first);
    const item = toActionItem(two[1]!)!;
    const response = { event_type: "ACCEPTED", reason: null, changed_to: null, actor: "you", created_at: "" } as const;
    expect(nextOpen(items, last!.key, { [first!.key]: { item, response } })).toBeUndefined();
  });
});

describe("today", () => {
  it("opens the most urgent decision", async () => {
    serve();
    show();
    expect(await screen.findByText("2 decisions wait for you")).toBeInTheDocument();
    expect(names()).toEqual(["Quantum Labs", "Initech Ltd"]);
    expect(screen.getByRole("heading", { level: 2, name: "Pause outreach" })).toBeInTheDocument();
    expect(await screen.findByText(/stays paused until the end date/)).toBeInTheDocument();
  });

  it("an answer is sent, stays visible and leads to the next decision", async () => {
    const mock = serve();
    show();
    fireEvent.click(await screen.findByText("Accept"));
    expect(await screen.findByText("1 decision waits for you")).toBeInTheDocument();
    expect(events(mock)).toEqual([{ event_type: "SHOWN" }, { event_type: "ACCEPTED" }]);
    expect(screen.getByRole("heading", { level: 2, name: "Pause outreach" })).toBeInTheDocument();
    expect(screen.getByText("Change the answer")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Next decision →"));
    expect(screen.getByRole("heading", { level: 2, name: "Contact them again" })).toHaveFocus();
    fireEvent.click(await screen.findByText("Reject"));
    fireEvent.click(screen.getByText("Wrong timing"));
    expect(await screen.findByText("All done")).toBeInTheDocument();
    expect(screen.queryByText("Next decision →")).toBeNull();
  });

  it("an answer that was not saved stays open", async () => {
    serve({ post: 409 });
    show();
    fireEvent.click(await screen.findByText("Accept"));
    expect(await screen.findByRole("alert")).toHaveTextContent("no longer current");
    expect(screen.getByText("2 decisions wait for you")).toBeInTheDocument();
  });

  it("says when the recommendation ended in the meantime", async () => {
    serve({ summary: (domain) => ({ ...demoSummary(domain), current_nba: null }) });
    show();
    expect(await screen.findByText("This recommendation ended")).toBeInTheDocument();
    expect(screen.queryByText("Accept")).toBeNull();
  });

  it("viewers read and cannot answer", async () => {
    useAuthStore.setState({ role: "viewer" });
    serve();
    show();
    await screen.findByText("What your answer does");
    expect(screen.queryByText("Accept")).toBeNull();
  });

  it("works when agents are off, and says when the approvals failed", async () => {
    serve({ proposals: [503, {}] });
    const { unmount } = show();
    await screen.findByText("2 decisions wait for you");
    expect(screen.queryByRole("alert")).toBeNull();
    unmount();
    serve({ proposals: [500, {}] });
    show();
    expect(await screen.findByText("The approvals could not be loaded")).toBeInTheDocument();
    expect(screen.getByText("2 decisions wait for you")).toBeInTheDocument();
  });

  it("explains an empty list, a new workspace and an error", async () => {
    serve({ accounts: [200, list([{ ...two[0]!, action_response: "REJECTED" }])] });
    let view = show();
    expect(await screen.findByText("Nothing waits for a decision")).toBeInTheDocument();
    view.unmount();
    serve({ accounts: [200, list([])] });
    view = show();
    expect(await screen.findByText("No accounts yet")).toBeInTheDocument();
    view.unmount();
    serve({ accounts: [500, {}] });
    show();
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be loaded");
  });

  it("says when the list covers only part of the accounts", async () => {
    serve({ accounts: [200, list(two, { total: 480, has_next: true })] });
    show();
    expect(await screen.findByText(/the 2 most fatigued of 480 accounts/)).toBeInTheDocument();
  });

  it("the demo sends nothing", async () => {
    useAuthStore.getState().enterDemo();
    const mock = serve();
    show();
    expect(screen.getByText("15 decisions wait for you")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Accept"));
    expect(await screen.findByText("14 decisions wait for you")).toBeInTheDocument();
    expect(mock).not.toHaveBeenCalled();
  });
});

describe("navigation", () => {
  it("Ctrl K finds an account, and Escape returns to the page", async () => {
    useAuthStore.getState().enterDemo();
    show();
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    const field = screen.getByRole("combobox", { name: "Search pages and accounts" });
    expect(field).toHaveFocus();
    fireEvent.change(field, { target: { value: "globex" } });
    fireEvent.keyDown(field, { key: "Enter" });
    expect(push).toHaveBeenCalledWith("/accounts/globex.com");
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    fireEvent.keyDown(screen.getByRole("combobox", { name: "Search pages and accounts" }), { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("an account is divided into tabs that work with the keyboard", async () => {
    useAuthStore.getState().enterDemo();
    show(<AccountDetailPage />);
    expect(screen.queryByText("Who we know")).toBeNull();
    fireEvent.keyDown(screen.getByRole("tab", { name: "Overview" }), { key: "ArrowRight" });
    expect(screen.getByRole("tab", { name: "People" })).toHaveFocus();
    expect(await screen.findByText("Who we know")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: "Fatigue" }));
    expect(screen.getByText("What the score is made of")).toBeInTheDocument();
  });
});
