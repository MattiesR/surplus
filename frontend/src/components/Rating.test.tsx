import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, type Run } from "../api/client";
import { RateRun } from "./Rating";
import { RunsList } from "./Runs";

let root: Root;
let host: HTMLElement;

async function show(node: ReactNode): Promise<void> {
  await act(async () => {
    root.render(<QueryClientProvider client={new QueryClient()}>{node}</QueryClientProvider>);
  });
}

const button = (name: string) => [...host.querySelectorAll("button")].find((b) => b.textContent?.includes(name))!;

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.body.appendChild(document.createElement("div"));
  root = createRoot(host);
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("RateRun", () => {
  it("sets a rating, and pressing the chosen one takes it back", async () => {
    const rate = vi.spyOn(api, "rateRun").mockResolvedValue({} as Run);
    await show(<RateRun run={{ id: 7, rating: "bad" }} />);
    expect(button("Good").getAttribute("aria-pressed")).toBe("false");
    expect(button("Bad").getAttribute("aria-pressed")).toBe("true");
    await act(async () => button("Good").click());
    expect(rate).toHaveBeenLastCalledWith(7, "good");
    await vi.waitFor(() => expect(button("Bad").disabled).toBe(false));
    await act(async () => button("Bad").click());
    expect(rate).toHaveBeenLastCalledWith(7, null);
  });

  it("says why a rating was not saved", async () => {
    vi.spyOn(api, "rateRun").mockRejectedValue(new ApiError(409, "a run can be rated once it has ended"));
    await show(<RateRun run={{ id: 7, rating: null }} />);
    await act(async () => button("Good").click());
    await vi.waitFor(() => expect(host.querySelector('[role="alert"]')?.textContent).toContain("once it has ended"));
  });
});

describe("RunsList", () => {
  it("shows each run's rating", async () => {
    const run = (id: number, rating: Run["rating"]) =>
      ({ id, name: `r${id}`, task_id: "T-001", state: "done", resolution: "merged", commits: 1, rating }) as Run;
    vi.spyOn(api, "runs").mockResolvedValue([run(3, "good"), run(2, "bad"), run(1, null)]);
    await show(<RunsList projectId="demo" />);
    await vi.waitFor(() => expect(host.querySelectorAll("tbody tr")).toHaveLength(3));
    const marks = [...host.querySelectorAll("tbody tr")].map(
      (tr) => tr.querySelector('[role="img"]')?.getAttribute("aria-label") ?? null,
    );
    expect(marks).toEqual(["Rated good", "Rated bad", null]);
  });
});
