import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, type ForecastContext } from "../api/client";
import { calendarLine, ForecastContextCard } from "./ForecastContext";

const NONE = { configured: false, fetched_at: null, covers_until: null, busy_hours_next_week: null };
const FETCHED = {
  configured: true,
  fetched_at: "2026-12-20T12:00:00Z",
  covers_until: "2027-03-14T12:00:00Z",
  busy_hours_next_week: 6.5,
};
const XMAS = { first_day: "2026-12-24", last_day: "2026-12-26" };
const DATA: ForecastContext = { days_off: [XMAS], calendar: NONE, timezone: "UTC" };

const show = (data: ForecastContext) => {
  vi.spyOn(api, "forecastContext").mockResolvedValue(data);
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ForecastContextCard />
    </QueryClientProvider>,
  );
};

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("calendarLine", () => {
  it("says what is known and how old it is", () => {
    const now = new Date("2026-12-23T12:00:00Z");
    expect(calendarLine(NONE, now)).toBe("No on-demand calendar.");
    expect(calendarLine({ ...NONE, configured: true }, now)).toBe("Link stored, not fetched yet.");
    expect(calendarLine(FETCHED, now)).toMatch(/^6.5 busy hours in the next 7 days\. Fetched \S/);
    expect(calendarLine(FETCHED, new Date("2027-04-01T00:00:00Z"))).toMatch(/^Out of date/);
  });
});

describe("ForecastContextCard", () => {
  it("adds one day or a range, and removes a range", async () => {
    show(DATA);
    const add = vi.spyOn(api, "addDaysOff").mockResolvedValue({ ...DATA, days_off: [] });
    const remove = vi.spyOn(api, "removeDaysOff").mockResolvedValue(DATA);
    fireEvent.click(await screen.findByRole("button", { name: "Remove 2026-12-24 to 2026-12-26" }));
    await waitFor(() => expect(remove.mock.calls[0]?.[0]).toEqual(XMAS));
    fireEvent.change(screen.getByLabelText("First day off"), { target: { value: "2026-11-02" } });
    fireEvent.click(screen.getByRole("button", { name: "Add days off" }));
    await waitFor(() => expect(add.mock.calls[0]?.[0]).toEqual({ first_day: "2026-11-02", last_day: "2026-11-02" }));
  });

  it("offers the refresh only with a stored link, and shows why it failed", async () => {
    show(DATA);
    expect(await screen.findByText("surplus calendar url --on-demand")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Refresh calendar" })).toBeNull();
    cleanup();
    show({ ...DATA, calendar: FETCHED });
    vi.spyOn(api, "refreshCalendar").mockRejectedValue(new Error("Not refreshed: HTTP 404."));
    fireEvent.click(await screen.findByRole("button", { name: "Refresh calendar" }));
    expect((await screen.findByRole("alert")).textContent).toContain("HTTP 404");
  });
});
