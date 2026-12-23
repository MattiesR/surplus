import { describe, expect, it } from "vitest";
import { targetExplanation } from "./WeeklyTarget";

describe("targetExplanation", () => {
  it("is a plain hard stop up to 90", () => {
    expect(targetExplanation(90)).toBe("Agents never take the week past 90%.");
  });
  it("explains the end-of-week sweep above 90", () => {
    const text = targetExplanation(100);
    expect(text).toContain("48 h before the weekly reset");
    expect(text).toContain("up to 100%");
    expect(text).toContain("at most 96 h before the reset");
  });
});
