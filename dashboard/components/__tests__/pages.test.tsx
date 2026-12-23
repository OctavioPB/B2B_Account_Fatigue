import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AccountDetailPage from "@/app/accounts/[domain]/page";
import AccountsPage from "@/app/accounts/page";
import DashboardPage from "@/app/dashboard/page";
import SettingsPage from "@/app/settings/page";
import { useAuthStore } from "@/lib/store/auth";

vi.mock("next/navigation", () => ({
  useParams: () => ({ domain: "acme.com" }),
  usePathname: () => "/accounts",
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}));

const PAGES = { AccountsPage, DashboardPage, AccountDetailPage };
const SAMPLE_NAMES = /Acme Corp|Globex|Initech|Sarah Chen/;

function show(Component: React.ComponentType) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <Component />
    </QueryClientProvider>,
  );
}

const respond = (status: number, body: unknown) =>
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify(body), { status })),
  );

const ACCOUNT = {
  id: "1", domain: "acme.com", display_name: "Real Company", industry: null, arr_band: "MID_MARKET",
  employee_count: null, committee_size: 2, is_active: true, created_at: "", updated_at: "",
};

beforeEach(() => useAuthStore.setState({ token: "t", isDemo: false }));
afterEach(() => vi.unstubAllGlobals());

describe("customers never see sample data", () => {
  it.each(Object.entries(PAGES))("%s shows an error when the service fails", async (_, Component) => {
    respond(500, {});
    show(Component);
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be loaded");
    expect(document.body.textContent).not.toMatch(SAMPLE_NAMES);
  });

  it("an empty workspace offers to connect the CRM", async () => {
    respond(200, { items: [], total: 0, page: 1, page_size: 50, has_next: false });
    show(AccountsPage);
    expect(await screen.findByText("No accounts yet")).toBeInTheDocument();
  });

  it("missing scores are named, not replaced", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) =>
      new Response(
        JSON.stringify(
          /timeline|committee/.test(url)
            ? []
            : {
                account: ACCOUNT, fatigue: null, intent: null, churn: null, current_nba: null, data_as_of: null,
                signal_coverage: { sources_connected: [], sources_missing: ["email", "crm"], members_known: 2, members_with_activity: 0 },
              },
        ),
        { status: 200 },
      ),
    ));
    show(AccountDetailPage);
    expect(await screen.findAllByText("Not computed yet")).toHaveLength(3);
    expect(screen.getByText("No events in 24 hours")).toBeInTheDocument();
    expect(screen.getByText("Real Company")).toBeInTheDocument();
  });
});

describe("demo", () => {
  beforeEach(() => {
    useAuthStore.setState({ token: "demo", isDemo: true });
    respond(500, {});
  });

  it.each(Object.entries(PAGES))("%s uses the samples and no request", async (_, Component) => {
    show(Component);
    expect(document.body.textContent).toMatch(SAMPLE_NAMES);
    expect(fetch).not.toHaveBeenCalled();
  });

  it("settings cannot be changed", () => {
    show(SettingsPage);
    expect(screen.getByRole("button", { name: "Disconnect" })).toBeDisabled();
  });
});
