import { describe, expect, it } from "vitest";
import { phoneStatus } from "./phone";

describe("phoneStatus", () => {
  it("guides through setup", () => {
    expect(phoneStatus({ token_set: false, connected: false, paired: null })).toMatch(/BotFather/);
    expect(phoneStatus({ token_set: true, connected: true, paired: null })).toMatch(/\/pair CODE/);
  });
  it("says when a paired bot is offline", () => {
    const paired = { name: "me", paired_at: "2026-12-16T12:00:00Z" };
    expect(phoneStatus({ token_set: true, connected: true, paired })).toMatch(/^Paired with me since/);
    expect(phoneStatus({ token_set: true, connected: false, paired })).toMatch(/cannot be reached/);
  });
});
