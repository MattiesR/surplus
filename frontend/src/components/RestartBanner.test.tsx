import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { Restart } from "../api/client";
import { RestartBanner } from "./RestartBanner";

const banner = () => screen.getByRole("region", { name: /Restart Surplus to use its new code/ }).textContent;
const restart = (over: Partial<Restart> = {}): Restart => ({
  service: true,
  active_runs: 0,
  blocks_runs: false,
  automatic: false,
  waiting_for: [],
  problem: null,
  ...over,
});

afterEach(cleanup);

describe("RestartBanner", () => {
  it("is absent while the server runs its current code", () => {
    expect(render(<RestartBanner restart={null} />).container.innerHTML).toBe("");
  });

  it("names the command for the way Surplus was started", () => {
    const { rerender } = render(<RestartBanner restart={restart()} />);
    expect(banner()).toContain("run systemctl --user restart surplus.");
    expect(banner()).not.toContain("active");
    expect(banner()).not.toContain("No new agent run");
    rerender(<RestartBanner restart={restart({ service: false, blocks_runs: true })} />);
    expect(banner()).toContain("stop surplus serve and start it again.");
    expect(banner()).toContain("No new agent run starts until then.");
    expect(banner()).not.toContain("systemctl");
  });

  it("warns about runs that a restart would end", () => {
    const { rerender } = render(<RestartBanner restart={restart({ active_runs: 1 })} />);
    expect(banner()).toContain("1 agent run is active. A restart now ends it early.");
    rerender(<RestartBanner restart={restart({ active_runs: 2 })} />);
    expect(banner()).toContain("2 agent runs are active. A restart now ends them early.");
  });

  it("asks for nothing while Surplus restarts by itself, and says what it waits for", () => {
    const own = restart({ automatic: true, blocks_runs: true, active_runs: 2, waiting_for: ["2 agent runs", "a chat answer"] });
    const { rerender } = render(<RestartBanner restart={own} />);
    const text = () => screen.getByRole("region", { name: /Surplus restarts by itself/ }).textContent;
    expect(text()).toContain("has ended: 2 agent runs, a chat answer.");
    expect(text()).toContain("No new agent run starts until then.");
    expect(text()).not.toMatch(/systemctl|ends them early/);
    rerender(<RestartBanner restart={{ ...own, active_runs: 0, waiting_for: [] }} />);
    expect(text()).toContain("checks that the new code can start");
  });

  it("gives the reason when Surplus did not restart by itself", () => {
    const problem = "the new code cannot start: ModuleNotFoundError: No module named 'x'";
    render(<RestartBanner restart={restart({ blocks_runs: true, problem })} />);
    expect(banner()).toContain(`did not restart by itself: ${problem}. The old version keeps running.`);
    expect(banner()).toContain("To restart it anyway, run systemctl --user restart surplus on your PC.");
  });
});
