import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import GovernorPage from "@/app/governor/page";
import { demoGovernor, demoSenders } from "@/lib/demo/governor";
import { useAuthStore } from "@/lib/store/auth";

vi.mock("next/navigation", () => ({
  usePathname: () => "/governor",
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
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

const show = () =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <GovernorPage />
    </QueryClientProvider>,
  );

const normal = (url: string): Reply => ({ status: 200, body: url.includes("senders") ? demoSenders() : demoGovernor() });

beforeEach(() => useAuthStore.setState({ token: "t", isDemo: false, role: "admin" }));
afterEach(() => vi.unstubAllGlobals());

describe("governor page", () => {
  it("says what would have happened while nothing is enforced", async () => {
    serve(normal);
    show();
    expect((await screen.findAllByText("would wait")).length).toBe(2);
    // An opt-out applies in every mode
    expect(screen.getByText("denied")).toBeInTheDocument();
    expect(screen.getByText("11 of 10 units")).toBeInTheDocument();
  });

  it("warns before enforcing", async () => {
    const mock = serve((url, init) => (init?.method === "PUT" ? { status: 204 } : normal(url)));
    show();
    fireEvent.change(await screen.findByLabelText("Mode"), { target: { value: "enforce" } });
    expect(screen.getByText("Senders that ask will start to wait")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Change mode"));
    await waitFor(() => expect(mock.mock.calls.some(([, init]) => init?.body === '{"mode":"enforce"}')).toBe(true));
  });

  it("shows a new credential once", async () => {
    serve((url, init) =>
      init?.method === "POST" ? { status: 201, body: { ...demoSenders()[0], credential: "secret-credential" } } : normal(url),
    );
    show();
    fireEvent.change(await screen.findByLabelText("Name"), { target: { value: "Bot" } });
    fireEvent.click(screen.getByLabelText("deal"));
    fireEvent.click(screen.getByText("Register sender"));
    expect(await screen.findByText("secret-credential")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Done"));
    expect(screen.queryByText("secret-credential")).toBeNull();
  });

  it("only administrators can change it", async () => {
    useAuthStore.setState({ role: "revops" });
    serve(normal);
    show();
    expect(await screen.findByText("Research agent")).toBeInTheDocument();
    expect(screen.queryByText("Change mode")).toBeNull();
    expect(screen.queryByText("Revoke")).toBeNull();
  });

  it("explains that the feature is off", async () => {
    serve(() => ({ status: 503, body: { error: "The Outreach Governor is not enabled" } }));
    show();
    expect(await screen.findByText(/not enabled for this installation/)).toBeInTheDocument();
  });
});
