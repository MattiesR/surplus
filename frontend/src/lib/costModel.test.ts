import { describe, expect, it } from "vitest";
import {
  familyLabel,
  fitConsequence,
  fitReasons,
  fitStatus,
  perMillion,
  r2Text,
  r2Verdict,
  windowsSummary,
} from "./costModel";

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

describe("r2Verdict", () => {
  it("compares R² with the threshold", () => {
    expect(r2Verdict(0.934, 0.7)).toBe("R² 0.93 (needs ≥ 0.70): token counts explain the rises well.");
    expect(r2Verdict(0.42, 0.7)).toBe("R² 0.42 is below 0.70: token counts explain the rises poorly.");
    expect(r2Verdict(null, 0.7)).toBe("R² —: nothing to fit yet.");
  });

  it("never rounds a value just under the threshold up to it", () => {
    expect(r2Verdict(0.6999, 0.7)).toContain("R² 0.69 is below 0.70");
  });

  it("handles a negative R² (a fit worse than the mean)", () => {
    expect(r2Verdict(-0.25, 0.7)).toContain("R² -0.25 is below");
  });
});

describe("windowsSummary", () => {
  it("names the windows used and the ones left out for invisible usage", () => {
    expect(windowsSummary({ n_windows: 50, dropped_windows: 10 }, 6)).toBe(
      "Fitted on 50 windows; 10 of 60 left out for usage the logs cannot see.",
    );
  });

  it("says nothing about dropping when nothing was dropped", () => {
    expect(windowsSummary({ n_windows: 12, dropped_windows: 0 }, 6)).toBe("Fitted on 12 windows.");
  });

  it("flags too few windows", () => {
    expect(windowsSummary({ n_windows: 1, dropped_windows: 0 }, 6)).toBe("Fitted on 1 window (needs 6).");
    expect(windowsSummary({ n_windows: 3, dropped_windows: 2 }, 6)).toBe(
      "Fitted on 3 windows (needs 6); 2 of 5 left out for usage the logs cannot see.",
    );
  });
});

describe("fitReasons", () => {
  it("turns the backend reasons into sentences", () => {
    expect(
      fitReasons({ reasons: ["dropped 3 windows with measured invisible usage", "R² 0.512 < 0.7", ""] }),
    ).toEqual(["Dropped 3 windows with measured invisible usage.", "R² 0.512 < 0.7."]);
    expect(fitReasons({ reasons: [] })).toEqual([]);
  });
});

describe("fitConsequence", () => {
  it("says what a flagged fit changes", () => {
    expect(fitConsequence({ low_confidence: true })).toContain("does not rely on this fit");
    expect(fitConsequence({ low_confidence: false })).toContain("uses this fit");
  });
});
