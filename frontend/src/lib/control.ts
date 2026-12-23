import type { components } from "../api/schema";
import { since } from "./format";

export type ControlState = components["schemas"]["ControlOut"];
export type Tone = "ok" | "warning" | "paused";

/** A time today ("07:00") or later ("Tue 07:00"). */
function clock(t: Date, now: Date): string {
  return t.toDateString() === now.toDateString()
    ? t.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
    : t.toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" });
}

function dayAfter(c: ControlState): string {
  return c.holiday_last_day ? `the end of ${c.holiday_last_day}` : "it ends";
}

/** One line about quiet hours and holiday mode for the card, or null when neither is set (ADR 0030). */
export function modesSummary(c: ControlState): string | null {
  const parts: string[] = [];
  if (c.holiday_first_day && c.holiday_last_day) {
    const span =
      c.holiday_first_day === c.holiday_last_day
        ? c.holiday_first_day
        : `${c.holiday_first_day} to ${c.holiday_last_day}`;
    const what = c.holiday_allow_runs ? "automatic runs at any hour" : "no automatic runs";
    parts.push(`${c.holiday_now ? "On holiday" : "Holiday"} ${span}: ${what}.`);
  }
  if (c.quiet_hours) {
    const overridden = c.quiet_now && c.holiday_now && c.holiday_allow_runs ? " (lifted by the holiday)" : "";
    parts.push(`Quiet hours ${c.quiet_hours}${overridden}.`);
  }
  return parts.length ? parts.join(" ") : null;
}

/** One headline for the control card: pause beats the kill switch beats quiet/holiday beats the dispatcher. */
export function controlHeadline(c: ControlState, now: Date = new Date()): { tone: Tone; text: string } {
  if (c.paused) {
    if (c.paused_indefinitely) return { tone: "paused", text: "Paused until you resume" };
    const when = c.paused_until ? clock(new Date(c.paused_until), now) : "";
    return { tone: "paused", text: `Paused until ${when}`.trim() };
  }
  if (c.user_active && !(c.auto_enabled && c.run_while_active))
    return { tone: "warning", text: "You are active: no new automatic runs start" };
  if (c.user_active) return { tone: "ok", text: "You are active; agents keep working next to you" };
  if (!c.auto_enabled) return { tone: "ok", text: "Automatic runs are off" };
  if (c.modes_block) {
    if (c.holiday_now) return { tone: "paused", text: `Holiday: no automatic runs until ${dayAfter(c)}` };
    const until = c.quiet_until ? ` until ${clock(new Date(c.quiet_until), now)}` : "";
    return { tone: "paused", text: `Quiet hours: no automatic runs${until}` };
  }
  if (c.auto_start) return { tone: "ok", text: "Agents may use spare capacity now" };
  return { tone: "ok", text: "Not paused, and you are idle" };
}

/** What the "Ask Claude for the reset time" switch does, and how the last message went (ADR 0040). */
export function resetMessageText(c: ControlState, now: Date = new Date()): string {
  const what = c.reset_message
    ? "After a reset Claude may report no new reset time until it gets a message. Surplus then sends one short Haiku message, also when automatic runs are off, at most once an hour. It costs a little quota and starts the 5-hour window."
    : "Off: after a reset, the reset time may stay unknown and automatic runs may have to wait until you use Claude yourself.";
  if (!c.reset_message_at) return what;
  const failed = c.reset_message_error ? `, without success: ${c.reset_message_error}` : "";
  return `${what} Last sent ${since(c.reset_message_at, now)}${failed}.`;
}

export const PAUSE_CHOICES: { label: string; duration: string | null }[] = [
  { label: "Pause 1 h", duration: "1h" },
  { label: "Pause 4 h", duration: "4h" },
  { label: "Pause until tomorrow", duration: "16h" },
  { label: "Pause until I resume", duration: null },
];
