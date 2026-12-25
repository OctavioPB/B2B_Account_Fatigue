import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import LoginPage from "@/app/login/page";
import SettingsPage from "@/app/settings/page";
import { PlaybookPanel, write } from "@/components/PlaybookPanel";
import { demoPlaybook, demoVersions } from "@/lib/demo/settings";
import { useAuthStore } from "@/lib/store/auth";
import type { Role } from "@/lib/types";

const push = vi.fn();
vi.mock("next/navigation", () => ({
  usePathname: () => "/settings",
  useRouter: () => ({ push, replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));

type Reply = [status: number, body: unknown];
function serve(routes: Record<string, Reply>) {
  const mock = vi.fn(async (url: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${new URL(url).pathname.replace("/v1", "")}`;
    const [status, body] = routes[key] ?? [404, {}];
    return new Response(JSON.stringify(body), { status });
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

function show(node: React.ReactNode, role: Role = "revops") {
  useAuthStore.setState({ token: "t", isDemo: false, role });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

afterEach(() => vi.unstubAllGlobals());

const PLAYBOOK: Record<string, Reply> = {
  "GET /playbook": [200, demoPlaybook()],
  "GET /playbook/versions": [200, demoVersions()],
  "POST /playbook/preview": [200, { accounts: 20, affected: 14, role_weights_changed: false, examples: [] }],
  "PUT /playbook": [200, demoVersions()[0]],
};

describe("playbook", () => {
  it("changes a copy", () => {
    const before = demoPlaybook().settings;
    expect(write(before, "pause_days.high", 5).pause_days.high).toBe(5);
    expect(before.pause_days.high).toBe(10);
  });

  it("previews before it saves", async () => {
    const calls = serve(PLAYBOOK);
    show(<PlaybookPanel />);
    fireEvent.change(await screen.findByLabelText(/Pause at high fatigue/), { target: { value: "5" } });
    expect(screen.queryByText(/Save as version/)).toBeNull();
    fireEvent.click(screen.getByText("Preview change"));
    expect(await screen.findByText("This change would affect 14 of 20 accounts")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Save as version 2"));
    await waitFor(() => expect(calls.mock.calls.some(([, init]) => init?.method === "PUT")).toBe(true));
    const saved = calls.mock.calls.find(([, init]) => init?.method === "PUT");
    const body = JSON.parse(String(saved?.[1]?.body)) as { base_version: number; settings: { pause_days: object } };
    expect(body.base_version).toBe(1);
    expect(body.settings.pause_days).toEqual({ high: 5, critical: 30 });
  });

  it("is read-only for a seller", async () => {
    serve(PLAYBOOK);
    show(<PlaybookPanel />, "seller");
    expect(await screen.findByLabelText(/Pause at high fatigue/)).toBeDisabled();
    expect(screen.queryByText("Preview change")).toBeNull();
  });
});

it("only administrators see people", () => {
  serve({});
  const { unmount } = show(<SettingsPage />, "revops");
  expect(screen.queryByText("People and roles")).toBeNull();
  unmount();
  show(<SettingsPage />, "admin");
  expect(screen.getByText("People and roles")).toBeInTheDocument();
});

describe("sign-in", () => {
  const submit = () => {
    fireEvent.change(screen.getByLabelText("Work email"), { target: { value: "a@b.com" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "secret" } });
    fireEvent.click(screen.getByText("Sign in"));
  };

  it("a wrong password does not sign in", async () => {
    serve({ "POST /auth/token": [401, { detail: "Wrong email or password" }] });
    show(<LoginPage />);
    submit();
    expect(await screen.findByRole("alert")).toHaveTextContent("Wrong email or password");
    expect(push).not.toHaveBeenCalled();
  });

  it("a correct one does, with the role from the service", async () => {
    const session = { access_token: "jwt", expires_in: 3600, tenant_slug: "acme", name: "Ana", role: "seller" };
    serve({ "POST /auth/token": [200, session] });
    show(<LoginPage />);
    submit();
    await waitFor(() => expect(push).toHaveBeenCalledWith("/today"));
    expect(useAuthStore.getState()).toMatchObject({ token: "jwt", role: "seller", isDemo: false });
    expect(document.cookie).not.toContain("jwt");
  });
});
