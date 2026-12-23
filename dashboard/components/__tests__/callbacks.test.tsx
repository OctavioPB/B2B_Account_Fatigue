import { render, screen, waitFor } from "@testing-library/react";
import HubSpotCallbackPage from "@/app/connections/hubspot/page";
import SlackCallbackPage from "@/app/connections/slack/page";
import { finishSlack } from "@/lib/api/messages";
import { finishConnection } from "@/lib/api/settings";

const nav = vi.hoisted(() => ({ query: "", router: { push: vi.fn(), replace: vi.fn() } }));
vi.mock("next/navigation", () => ({
  usePathname: () => "/connections",
  useRouter: () => nav.router,
  useSearchParams: () => new URLSearchParams(nav.query),
}));
vi.mock("@/components/ui", async (original) => ({
  ...(await original<typeof import("@/components/ui")>()),
  Page: ({ children }: { children: React.ReactNode }) => <main>{children}</main>,
}));
vi.mock("@/lib/hooks/useLive", () => ({ useSession: () => ({ token: "token" }) }));
vi.mock("@/lib/api/settings", () => ({ finishConnection: vi.fn() }));
vi.mock("@/lib/api/messages", () => ({ finishSlack: vi.fn() }));

describe.each([
  ["HubSpot", HubSpotCallbackPage, vi.mocked(finishConnection)],
  ["Slack", SlackCallbackPage, vi.mocked(finishSlack)],
])("%s return page", (name, CallbackPage, finish) => {
  beforeEach(() => {
    vi.clearAllMocks();
    nav.query = "code=c&state=s";
  });

  it("sends the code once and opens settings", async () => {
    finish.mockResolvedValue(undefined as never);
    const { rerender } = render(<CallbackPage />);
    rerender(<CallbackPage />);
    await waitFor(() => expect(nav.router.replace).toHaveBeenCalledWith("/settings"));
    expect(finish).toHaveBeenCalledTimes(1);
    expect(finish).toHaveBeenCalledWith({ code: "c", state: "s" }, "token");
  });

  it("says so when the approval was refused", () => {
    nav.query = "error=access_denied";
    render(<CallbackPage />);
    expect(screen.getByText(new RegExp(`${name} did not approve the connection`))).toBeInTheDocument();
    expect(finish).not.toHaveBeenCalled();
  });

  it("shows the reason when the connection fails", async () => {
    finish.mockRejectedValue(new Error("Expired code"));
    render(<CallbackPage />);
    expect(await screen.findByText(`${name} is not connected`)).toBeInTheDocument();
    expect(nav.router.replace).not.toHaveBeenCalled();
  });
});
