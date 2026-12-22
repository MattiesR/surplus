import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, type Telegram } from "../api/client";
import { PhoneCard } from "./Phone";

const PAIRED: Telegram = {
  token_set: true,
  connected: true,
  paired: { name: "me", paired_at: "2026-12-16T12:00:00Z" },
};

let root: Root;
let host: HTMLElement;

async function show(state: Telegram): Promise<void> {
  vi.spyOn(api, "telegram").mockResolvedValue(state);
  await act(async () => {
    root.render(
      <QueryClientProvider client={new QueryClient()}>
        <PhoneCard />
      </QueryClientProvider>,
    );
  });
  await vi.waitFor(() => expect(button("Send a test message")).toBeDefined());
}

function button(name: string): HTMLButtonElement | undefined {
  return [...host.querySelectorAll("button")].find((b) => b.textContent === name);
}

async function click(name: string): Promise<void> {
  await act(async () => button(name)?.click());
}

describe("PhoneCard test message", () => {
  beforeEach(() => {
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
    host = document.body.appendChild(document.createElement("div"));
    root = createRoot(host);
  });
  afterEach(async () => {
    await act(async () => root.unmount());
    host.remove();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("sends one message and says where it went", async () => {
    const send = vi.spyOn(api, "telegramTest").mockResolvedValue({ sent_to: "me" });
    await show(PAIRED);
    await click("Send a test message");
    await vi.waitFor(() =>
      expect(host.querySelector('[role="status"]')?.textContent).toBe("Test message sent to me. Check your phone."),
    );
    expect(send).toHaveBeenCalledTimes(1);
  });

  it("shows the server's reason, also when nothing is set up", async () => {
    vi.spyOn(api, "telegramTest").mockRejectedValue(new ApiError(409, "Not sent: no bot token is stored"));
    await show({ token_set: false, connected: false, paired: null });
    await click("Send a test message");
    await vi.waitFor(() => expect(host.querySelector('[role="alert"]')?.textContent).toContain("no bot token"));
    expect(host.querySelector('[role="status"]')).toBeNull();
  });
});
