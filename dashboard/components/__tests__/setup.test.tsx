import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import SetupPage from "@/app/setup/page";
import { AccessReviewPanel } from "@/components/AccessReviewPanel";
import { CommitteeMap } from "@/components/CommitteeMap";
import { demoAccessReview, demoCommitteeMap, demoSetup } from "@/lib/demo/settings";
import { useAuthStore } from "@/lib/store/auth";
import type { SetupStep } from "@/lib/types";

vi.mock("next/navigation", () => ({ usePathname: () => "/setup", useRouter: () => ({ push: vi.fn() }) }));

const show = (node: React.ReactNode) => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{node}</QueryClientProvider>);
const stub = (status: number, body: unknown, onPost = 204) => {
  const mock = vi.fn(async (_: string, init?: RequestInit) =>
    init?.method === "POST" ? new Response(onPost === 204 ? null : JSON.stringify({ detail: "Access changed" }), { status: onPost }) : new Response(JSON.stringify(body), { status }),
  );
  vi.stubGlobal("fetch", mock);
  return mock;
};

beforeEach(() => useAuthStore.setState({ token: "t", isDemo: false, role: "admin" }));
afterEach(() => vi.unstubAllGlobals());

describe("setup", () => {
  it("says what is true now and where to go", async () => {
    stub(200, demoSetup());
    show(<SetupPage />);
    expect(await screen.findByText(/5 of 7 steps are done/)).toBeInTheDocument();
    expect(screen.getByText(/1,610 of 7,452 records have no company/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Invite people →" })).toHaveAttribute("href", "/settings");
  });

  // The states that the API can return for each step
  it.each([
    ["CRM", ["DONE", "PROBLEM", "OPEN"]],
    ["IMPORT", ["DONE", "RUNNING", "PROBLEM", "OPEN"]],
    ["ACCOUNTS", ["DONE", "PROBLEM", "OPEN"]],
    ["AMOUNTS", ["DONE", "PROBLEM", "OPEN"]],
    ["SCORES", ["DONE", "RUNNING", "PROBLEM", "OPEN"]],
    ["REPORT", ["DONE", "OPEN"]],
    ["PEOPLE", ["DONE", "RUNNING", "OPEN"]],
  ] as [SetupStep["key"], SetupStep["state"][]][])("%s has a sentence for each state", async (key, states) => {
    for (const state of states) {
      stub(200, { is_complete: false, steps: [{ key, state, count: 1, total: 2 }] });
      const { unmount } = show(<SetupPage />);
      const item = await screen.findByRole("listitem");
      expect(item.children[1].textContent!.length).toBeGreaterThan(10);
      unmount();
    }
  });
});

describe("committee map", () => {
  it("shows roles, states and gaps", async () => {
    stub(200, demoCommitteeMap());
    show(<CommitteeMap domain="acme.com" />);
    expect(await screen.findByText("finance executive: contacted, no reply")).toBeInTheDocument();
    expect(screen.getAllByText("Nobody known yet")).toHaveLength(2);
  });

  it("says when it failed", async () => {
    stub(500, {});
    show(<CommitteeMap domain="acme.com" />);
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be loaded");
  });
});

describe("access review", () => {
  it("sends what was on the screen", async () => {
    const mock = stub(200, demoAccessReview());
    show(<AccessReviewPanel />);
    expect(await screen.findByText(/Sam Okoye \(seller\) never signed in/)).toBeInTheDocument();
    fireEvent.click(screen.getByText("Confirm that this access is right"));
    await waitFor(() => expect(mock.mock.calls.some(([, i]) => i?.method === "POST")).toBe(true));
    const [, init] = mock.mock.calls.find(([, i]) => i?.method === "POST")!;
    expect(JSON.parse(String(init?.body)).people[0]).toEqual({ id: "u-1", role: "admin" });
  });

  it("a change in the meantime is refused", async () => {
    stub(200, demoAccessReview(), 409);
    show(<AccessReviewPanel />);
    fireEvent.click(await screen.findByText("Confirm that this access is right"));
    expect(await screen.findByText("Access changed")).toBeInTheDocument();
  });
});
