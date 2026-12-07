import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "@/App";
import { ApiError, api } from "@/lib/api";
import { emptyOverview, facets, job, page, publicSettings } from "./fixtures";

vi.mock("@/lib/api", async (importOriginal) => {
  const mod = await importOriginal<typeof import("@/lib/api")>();
  const fns = Object.fromEntries(Object.keys(mod.api).map((k) => [k, vi.fn()]));
  return { ...mod, api: fns };
});

const mocked = api as unknown as Record<keyof typeof api, ReturnType<typeof vi.fn>>;

function renderAt(path: string) {
  return render(<MemoryRouter initialEntries={[path]}><App /></MemoryRouter>);
}

beforeEach(() => {
  vi.clearAllMocks();
  mocked.overview.mockResolvedValue(emptyOverview);
  mocked.facets.mockResolvedValue(facets);
  mocked.jobs.mockResolvedValue(page([]));
  mocked.profiles.mockResolvedValue([]);
  mocked.publicSettings.mockResolvedValue(publicSettings);
});

describe("navigation", () => {
  it("renders the overview and navigates through the sidebar", async () => {
    const user = userEvent.setup();
    renderAt("/");
    expect(await screen.findByText("No candidate profile")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Overview" })).toBeInTheDocument();

    const nav = screen.getAllByRole("navigation", { name: "Main" })[0];
    await user.click(within(nav).getByRole("link", { name: /All Jobs/ }));
    expect(await screen.findByRole("heading", { name: "All Jobs" })).toBeInTheDocument();
    await user.click(within(nav).getByRole("link", { name: /Settings/ }));
    expect(await screen.findByRole("heading", { name: "Settings" })).toBeInTheDocument();
  });

  it("shows a not-found page for unknown routes", async () => {
    renderAt("/nope");
    expect(await screen.findByText("Page not found")).toBeInTheDocument();
  });
});

describe("empty and error states", () => {
  it("explains how to collect jobs when the inventory is empty", async () => {
    renderAt("/jobs");
    expect(await screen.findByText("No jobs yet")).toBeInTheDocument();
    expect(screen.getByText("python scripts/collect_jobs.py")).toBeInTheDocument();
  });

  it("shows a backend-unreachable error with a working retry", async () => {
    const user = userEvent.setup();
    mocked.overview.mockRejectedValueOnce(new ApiError("network", "Cannot reach the API"));
    renderAt("/");
    expect(await screen.findByText("Backend unreachable")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Retry/ }));
    expect(await screen.findByText("No candidate profile")).toBeInTheDocument();
    expect(mocked.overview).toHaveBeenCalledTimes(2);
  });
});

describe("job filters", () => {
  it("lists jobs and sends filters to the API via the URL", async () => {
    const user = userEvent.setup();
    mocked.jobs.mockResolvedValue(page([job()]));
    renderAt("/jobs");
    expect(await screen.findByText("Java Developer")).toBeInTheDocument();
    expect(mocked.jobs).toHaveBeenLastCalledWith({ limit: 25, offset: 0 }, expect.anything());

    await user.selectOptions(await screen.findByLabelText("Country"), "India");
    await waitFor(() => expect(mocked.jobs).toHaveBeenLastCalledWith({ limit: 25, offset: 0, country: "India" }, expect.anything()));

    await user.type(screen.getByLabelText("Keyword (title, company, description)"), "spring{Enter}");
    await waitFor(() => expect(mocked.jobs).toHaveBeenLastCalledWith(
      expect.objectContaining({ country: "India", q: "spring" }), expect.anything()));
  });

  it("distinguishes 'no results for filters' from an empty database", async () => {
    renderAt("/jobs?country=India");
    expect(await screen.findByText("No jobs match these filters")).toBeInTheDocument();
  });

  it("new-jobs page always restricts to the last 7 days", async () => {
    renderAt("/jobs/new");
    await screen.findByRole("heading", { name: "New Jobs" });
    await waitFor(() => expect(mocked.jobs).toHaveBeenCalledWith(expect.objectContaining({ first_seen_days: 7 }), expect.anything()));
  });
});

describe("settings", () => {
  it("creates a profile without inventing values for empty fields", async () => {
    const user = userEvent.setup();
    mocked.createProfile.mockResolvedValue({});
    renderAt("/settings");
    await user.type(await screen.findByLabelText("Full name *"), "Jane Doe");
    await user.click(screen.getByRole("button", { name: "Create profile" }));
    await waitFor(() => expect(mocked.createProfile).toHaveBeenCalledTimes(1));
    const body = mocked.createProfile.mock.calls[0][0];
    expect(body).toMatchObject({
      full_name: "Jane Doe", total_experience_months: null, current_job_title: null,
      preferred_locations: [], requires_visa_sponsorship: null, remote_preference: "any",
    });
    expect(await screen.findByRole("status")).toHaveTextContent("Profile created");
  });

  it("shows validation errors returned by the API", async () => {
    const user = userEvent.setup();
    mocked.createProfile.mockRejectedValue(new ApiError("validation", "full_name: required", 422, ["full_name: required"]));
    renderAt("/settings");
    await user.type(await screen.findByLabelText("Full name *"), "x");
    await user.click(screen.getByRole("button", { name: "Create profile" }));
    expect(await screen.findByText("Invalid request")).toBeInTheDocument();
  });
});
