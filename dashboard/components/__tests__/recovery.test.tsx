import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RecoveryPanel } from "@/components/RecoveryPanel";
import { ScoreNote, ScoreValue } from "@/components/ScoreCertainty";
import { demoRecovery } from "@/lib/demo/recovery";
import { useAuthStore } from "@/lib/store/auth";
import type { ScoreEvidence } from "@/lib/types";

const show = () =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <RecoveryPanel domain="acme.com" />
    </QueryClientProvider>,
  );
const stub = (answer: (url: string, init?: RequestInit) => [number, unknown]) => {
  const mock = vi.fn(async (url: string, init?: RequestInit) => {
    const [status, body] = answer(url, init);
    return new Response(JSON.stringify(body), { status });
  });
  vi.stubGlobal("fetch", mock);
  return mock;
};

beforeEach(() => useAuthStore.setState({ token: "t", isDemo: false, role: "seller" }));
afterEach(() => vi.unstubAllGlobals());

describe("recovery", () => {
  it("shows the load, the date and that it changes nothing", async () => {
    stub(() => [200, demoRecovery("acme.com")]);
    show();
    expect(await screen.findByText("Contact load")).toBeInTheDocument();
    expect(screen.getByText(/does not change pauses/)).toBeInTheDocument();
    expect(screen.getByText("Set by hand. Not learned from data yet")).toBeInTheDocument();
  });

  it("single days can be read with the keyboard, and all as a table", async () => {
    stub(() => [200, demoRecovery("acme.com")]);
    show();
    const chart = await screen.findByRole("img", { name: /Contact load if nobody/ });
    expect(screen.queryByRole("status")).toBeNull();
    fireEvent.keyDown(chart, { key: "ArrowRight" });
    expect(screen.getByRole("status")).toHaveTextContent(/Likely \d+ to \d+/);
    fireEvent.click(screen.getByText("Show as table"));
    // Weeks from 28 days ago to 42 days ahead
    expect(within(screen.getByRole("table")).getAllByRole("row")).toHaveLength(12);
  });

  it("a plan shows the new date and can be removed", async () => {
    const mock = stub((url, init) => [
      200,
      url.endsWith("what-if") ? demoRecovery("acme.com", JSON.parse(String(init?.body)).contacts) : demoRecovery("acme.com"),
    ]);
    show();
    fireEvent.change(await screen.findByLabelText(/Contacts/), { target: { value: "5" } });
    fireEvent.click(screen.getByText("Calculate"));
    expect(await screen.findByText(/Ready again on .* instead of on/)).toBeInTheDocument();
    expect(screen.getByRole("img", { name: /with the planned contacts/ })).toBeInTheDocument();
    const [, init] = mock.mock.calls.find(([url]) => url.endsWith("what-if"))!;
    expect(JSON.parse(String(init?.body)).contacts).toHaveLength(5);
    fireEvent.click(screen.getByText("Remove the plan"));
    expect(screen.getByRole("img", { name: /if nobody/ })).toBeInTheDocument();
  });

  it("a plan after the end of the curve is refused", async () => {
    stub(() => [200, demoRecovery("acme.com")]);
    show();
    fireEvent.change(await screen.findByLabelText(/First one in/), { target: { value: "44" } });
    expect(screen.getByText("Calculate")).toBeDisabled();
  });

  it("is hidden when the feature is off, and says when it failed", async () => {
    const mock = stub(() => [503, {}]);
    const { container, unmount } = show();
    await waitFor(() => expect(mock).toHaveBeenCalled());
    await waitFor(() => expect(container).toBeEmptyDOMElement());
    unmount();
    stub(() => [500, {}]);
    show();
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be loaded");
  });

  it("the demo sends nothing", () => {
    useAuthStore.getState().enterDemo();
    const mock = stub(() => [500, {}]);
    show();
    fireEvent.click(screen.getByText("Calculate"));
    expect(mock).not.toHaveBeenCalled();
  });
});

describe("certainty of a score", () => {
  const evidence = (overrides: Partial<ScoreEvidence>): ScoreEvidence => ({ low: 20, high: 80, status: "enough", missing: [], ...overrides });
  const card = (e: ScoreEvidence | null, trained_on: string | null = null) =>
    render(
      <>
        <ScoreValue value={55} evidence={e} format={String} />
        <ScoreNote score={{ evidence: e, trained_on }} format={String} />
      </>,
    ).container;

  it("too little evidence gives a range and what is missing, not a number", () => {
    const text = card(evidence({ status: "insufficient", missing: ["FEW_SIGNALS", "ROLES_UNKNOWN"] })).textContent;
    expect(text).toContain("20–80");
    expect(text).not.toContain("55");
    expect(text).toContain("Missing: few signals; roles of the committee unknown");
  });

  it("other states keep the number", () => {
    expect(card(evidence({ status: "borderline" }), "SYNTHETIC").textContent).toMatch(/55Likely 20 to 80. Close to a limit.*synthetic data/);
    expect(card(null).textContent).toBe("55");
  });
});
