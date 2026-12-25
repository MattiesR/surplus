import { describe, expect, it } from "vitest";
import { controlHeadline, modesSummary, resetMessageText, type ControlState } from "./control";

const base: ControlState = {
  paused: false,
  paused_until: null,
  paused_indefinitely: false,
  pause_reason: "",
  user_active: false,
  activity_reason: null,
  last_seen: null,
  auto_start: false,
  reason: "no fresh reset times",
  checked_at: "2026-11-26T10:00:00Z",
  breaker_paused: [],
  auto_enabled: true,
  run_while_active: false,
  parallel_runs: 1,
  max_parallel_runs: 4,
  reset_message: true,
  reset_message_at: null,
  reset_message_error: null,
  quiet_hours: null,
  quiet_hours_text: null,
  quiet_now: false,
  quiet_until: null,
  holiday_first_day: null,
  holiday_last_day: null,
  holiday_until: null,
  holiday_allow_runs: false,
  holiday_now: false,
  modes_block: null,
  kept_going: [],
  timezone: "UTC",
};

describe("controlHeadline", () => {
  const now = new Date("2026-11-26T10:00:00Z");
  it("puts a pause first", () => {
    expect(controlHeadline({ ...base, paused: true, paused_indefinitely: true, user_active: true }, now)).toEqual({
      tone: "paused",
      text: "Paused until you resume",
    });
    const timed = controlHeadline({ ...base, paused: true, paused_until: "2026-11-26T11:00:00Z" }, now);
    expect(timed.tone).toBe("paused");
    expect(timed.text).toMatch(/^Paused until \S/);
  });
  it("says when automatic runs are off", () => {
    expect(controlHeadline({ ...base, auto_enabled: false }, now).text).toBe("Automatic runs are off");
  });
  it("shows the kill switch when the user is active", () => {
    expect(controlHeadline({ ...base, user_active: true }, now)).toEqual({
      tone: "warning",
      text: "You are active: no new automatic runs start",
    });
  });
  it("says agents keep working next to an active user who allowed it", () => {
    const shared = controlHeadline({ ...base, user_active: true, run_while_active: true }, now);
    expect(shared).toEqual({ tone: "ok", text: "You are active; agents keep working next to you" });
    const off = controlHeadline({ ...base, user_active: true, run_while_active: true, auto_enabled: false }, now);
    expect(off.tone).toBe("warning");
  });
  it("is calm otherwise, and only promises agent work when a start is allowed", () => {
    expect(controlHeadline(base, now)).toEqual({ tone: "ok", text: "Not paused, and you are idle" });
    expect(controlHeadline({ ...base, auto_start: true }, now).text).toContain("may use spare capacity");
  });
});

describe("quiet hours and holiday mode", () => {
  const now = new Date("2026-11-30T23:10:00Z");
  const quiet: ControlState = {
    ...base,
    quiet_hours: "mon-sun 22-24; mon-sun 0-7",
    quiet_now: true,
    quiet_until: "2026-12-01T07:00:00Z",
    modes_block: "quiet hours until Tue 07:00: no automatic runs",
  };
  const away: ControlState = {
    ...base,
    holiday_first_day: "2026-11-28",
    holiday_last_day: "2026-12-06",
    holiday_now: true,
  };
  it("headlines a block from quiet hours or a holiday", () => {
    const q = controlHeadline(quiet, now);
    expect(q.tone).toBe("paused");
    expect(q.text).toMatch(/^Quiet hours: no automatic runs until \S/);
    const h = controlHeadline({ ...away, modes_block: "holiday mode" }, now);
    expect(h).toEqual({ tone: "paused", text: "Holiday: no automatic runs until the end of 2026-12-06" });
  });
  it("lets a pause, the kill switch and the off switch come first", () => {
    expect(controlHeadline({ ...quiet, user_active: true }, now).tone).toBe("warning");
    expect(controlHeadline({ ...quiet, auto_enabled: false }, now).text).toBe("Automatic runs are off");
  });
  it("summarises what is set", () => {
    expect(modesSummary(base)).toBeNull();
    expect(modesSummary(quiet)).toBe("Quiet hours mon-sun 22-24; mon-sun 0-7.");
    expect(modesSummary(away)).toBe("On holiday 2026-11-28 to 2026-12-06: no automatic runs.");
    const lifted = modesSummary({
      ...quiet,
      holiday_first_day: away.holiday_first_day,
      holiday_last_day: away.holiday_last_day,
      holiday_now: true,
      holiday_allow_runs: true,
      modes_block: null,
    });
    expect(lifted).toBe(
      "On holiday 2026-11-28 to 2026-12-06: automatic runs at any hour. Quiet hours mon-sun 22-24; mon-sun 0-7 (lifted by the holiday).",
    );
    const one = { ...base, holiday_first_day: "2026-12-24", holiday_last_day: "2026-12-24" };
    expect(modesSummary(one)).toBe("Holiday 2026-12-24: no automatic runs.");
  });
});

describe("resetMessageText", () => {
  const now = new Date("2026-11-26T10:00:00Z");
  it("says what the switch does", () => {
    expect(resetMessageText(base, now)).toMatch(/one short Haiku message/);
    expect(resetMessageText({ ...base, auto_enabled: false }, now)).toMatch(/also when automatic runs are off/);
    expect(resetMessageText(base, now)).not.toMatch(/Last sent/);
    expect(resetMessageText({ ...base, reset_message: false }, now)).toMatch(/^Off:/);
  });
  it("shows when the last message was sent and why it failed", () => {
    const sent = { ...base, reset_message_at: "2026-11-26T09:30:00Z" };
    expect(resetMessageText(sent, now)).toMatch(/Last sent 30 min ago\.$/);
    expect(resetMessageText({ ...sent, reset_message_error: "no answer" }, now)).toMatch(
      /ago, without success: no answer\.$/,
    );
  });
});
