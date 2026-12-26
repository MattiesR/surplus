import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { RebuildBanner } from "./RebuildBanner";

const banner = () => screen.getByRole("region", { name: /Build the dashboard/ }).textContent;

afterEach(cleanup);

describe("RebuildBanner", () => {
  it("is absent while the pages are up to date", () => {
    expect(render(<RebuildBanner rebuild={null} />).container.innerHTML).toBe("");
  });

  it("names the command, with the packages first when those changed", () => {
    const { rerender } = render(<RebuildBanner rebuild={{ install: false }} />);
    expect(banner()).toContain("run make build in the Surplus folder. Then reload this page.");
    rerender(<RebuildBanner rebuild={{ install: true }} />);
    expect(banner()).toContain("run make install && make build in the Surplus folder.");
  });
});
