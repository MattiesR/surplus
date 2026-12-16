import { describe, expect, it } from "vitest";
import { familyLabel, fitStatus, perMillion, r2Text } from "./costModel";

describe("perMillion", () => {
  it("scales to % per million weighted tokens with 3 significant digits", () => {
    expect(perMillion(1e-5)).toBe("10");
    expect(perMillion(1.23456e-6)).toBe("1.23");
    expect(perMillion(4.2e-9)).toBe("0.0042");
    expect(perMillion(0)).toBe("0");
    expect(perMillion(0.0123456)).toBe("12,346");
  });
});

describe("r2Text", () => {
  it("shows two decimals or a dash when nothing was fitted", () => {
    expect(r2Text(0.93456)).toBe("0.93");
    expect(r2Text(null)).toBe("—");
  });
});

describe("fitStatus", () => {
  it("names the flag", () => {
    expect(fitStatus({ low_confidence: true }).label).toBe("Low confidence");
    expect(fitStatus({ low_confidence: false }).label).toBe("Trusted");
  });
});

describe("familyLabel", () => {
  it("capitalises known families and keeps unknown ones", () => {
    expect(familyLabel("opus")).toBe("Opus");
    expect(familyLabel("fable")).toBe("fable");
  });
});
