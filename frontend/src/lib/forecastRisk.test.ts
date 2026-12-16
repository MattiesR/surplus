import { describe, expect, it } from "vitest";
import { RISKS, riskExplanation } from "./forecastRisk";

describe("forecast risk", () => {
  it("offers three levels, cautious first", () => {
    expect(RISKS.map((r) => r.value)).toEqual(["cautious", "balanced", "aggressive"]);
  });
  it("explains each level", () => {
    expect(riskExplanation("cautious")).toMatch(/busiest past week/);
    expect(riskExplanation("balanced")).toMatch(/75th-percentile/);
    expect(riskExplanation("balanced")).toMatch(/pause Surplus/);
    expect(riskExplanation("aggressive")).toMatch(/median week/);
  });
});
