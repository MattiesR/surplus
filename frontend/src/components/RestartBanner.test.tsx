import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { RestartBanner } from "./RestartBanner";

const banner = () => screen.getByRole("region", { name: /Restart Surplus to use its new code/ }).textContent;

afterEach(cleanup);

describe("RestartBanner", () => {
  it("is absent while the server runs its current code", () => {
    expect(render(<RestartBanner restart={null} />).container.innerHTML).toBe("");
  });

  it("names the command for the way Surplus was started", () => {
    const { rerender } = render(<RestartBanner restart={{ service: true, active_runs: 0 }} />);
    expect(banner()).toContain("run systemctl --user restart surplus.");
    expect(banner()).not.toContain("active");
    rerender(<RestartBanner restart={{ service: false, active_runs: 0 }} />);
    expect(banner()).toContain("stop surplus serve and start it again.");
    expect(banner()).not.toContain("systemctl");
  });

  it("warns about runs that a restart would end", () => {
    const { rerender } = render(<RestartBanner restart={{ service: true, active_runs: 1 }} />);
    expect(banner()).toContain("1 agent run is active. A restart now ends it early.");
    rerender(<RestartBanner restart={{ service: true, active_runs: 2 }} />);
    expect(banner()).toContain("2 agent runs are active. A restart now ends them early.");
  });
});
