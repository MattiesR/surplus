import type { Telegram, TelegramTest } from "../api/client";

/** One line about the Telegram bot's state (ADR 0026), and what to do next. */
export function phoneStatus(t: Telegram): string {
  if (!t.token_set) return "Not set up. Create a bot with @BotFather, then run `surplus telegram token`.";
  if (!t.paired) return "Bot token stored. Pair your phone: get a code and send /pair CODE to your bot.";
  const since = new Date(t.paired.paired_at).toLocaleDateString();
  const who = t.paired.name ? ` with ${t.paired.name}` : "";
  return t.connected
    ? `Paired${who} since ${since}. Run reports, questions and alerts go to your phone.`
    : `Paired${who} since ${since}, but Telegram cannot be reached right now.`;
}

/** What the Phone card says after a test message went out. */
export function testSent(r: TelegramTest): string {
  return `Test message sent to ${r.sent_to || "the paired chat"}. Check your phone.`;
}
