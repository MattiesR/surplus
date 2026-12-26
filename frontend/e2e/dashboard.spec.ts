import { expect, type Page, test } from "@playwright/test";
import { readFileSync } from "node:fs";

const token = () => readFileSync("/tmp/surplus-e2e/config/api_token", "utf8").trim();

/** The button is on the first screen until there is a reading, and folded away with the limits after that. */
async function readLimits(page: Page) {
  await expect(page.getByTestId("control-headline")).toBeVisible();
  await page.getByText("Limits and use this week").click();
  await page.getByRole("button", { name: "Read limits now" }).click();
  await expect(page.getByRole("meter")).toHaveCount(2);
}

test("the first screen has one number, and pauses the agents", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  await readLimits(page);
  await expect(page.getByRole("region", { name: "This week", exact: true })).toContainText(/\d+%/);
  await page.getByRole("button", { name: "Pause agents" }).click();
  await expect(page.getByTestId("control-headline")).toContainText("Paused");
  await page.getByRole("button", { name: "Resume agents" }).click();
  await expect(page.getByRole("button", { name: "Pause agents" })).toBeVisible();
});

for (const [width, height] of [[1280, 900], [390, 844]] as const) {
  test(`no page is wider than a ${width} px screen, and all menus work`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await page.goto(`/auth?token=${token()}`);
    await expect(page.getByTestId("control-headline")).toBeVisible();
    for (const fold of await page.locator("details.fold > summary").all()) await fold.click();
    const fits = async (where: string) =>
      expect(await page.evaluate(() => document.documentElement.scrollWidth), where).toBeLessThanOrEqual(width);
    await fits("dashboard");
    await page.getByRole("link", { name: "Settings", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Devices and checks" })).toBeVisible();
    await fits("settings");
    const nav = page.getByRole("navigation").filter({ visible: true }).first();
    for (const name of [/Review/, /Inbox/, /Projects/]) {
      await nav.getByRole("link", { name }).click();
      await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
      await fits(String(name));
    }
  });
}

test("unauthenticated visitors see the sign-in hint", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("Not signed in")).toBeVisible();
});

test("dashboard shows gauges after reading limits", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  await readLimits(page);
  await expect(page.getByRole("meter")).toHaveCount(2);
  await expect(page.getByRole("heading", { name: "5-hour window" })).toBeVisible();
  await expect(page.getByText(/Resets in/).first()).toBeVisible();
  await page.goto("/settings");
  await expect(page.getByText("probe", { exact: true })).toBeVisible();
});

test("manual calibration is keyboard-usable and validated", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  await page.goto("/settings");
  const card = page.getByRole("region", { name: "Manual calibration" });
  const input = card.getByLabel("% used");
  await input.fill("150");
  await expect(card.getByRole("button", { name: "Save" })).toBeDisabled();
  await input.fill("34");
  await input.press("Enter");
  await expect(input).toHaveValue("");
});

test("chart has a table view", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  await readLimits(page);
  const card = page.getByRole("region", { name: /Weekly limit used this week/ });
  await card.getByRole("button", { name: "Table" }).click();
  await expect(card.getByRole("table")).toBeVisible();
});

test("pause and resume agent runs from the settings page", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  await page.goto("/settings");
  const card = page.getByRole("region", { name: "Agent runs" });
  await card.getByLabel("Reason (optional)").fill("e2e demo");
  await card.getByRole("button", { name: "Pause 4 h" }).click();
  await expect(card.getByTestId("control-headline")).toContainText("Paused until");
  await expect(card.getByText("Reason: e2e demo")).toBeVisible();
  await card.getByRole("button", { name: "Resume" }).click();
  await expect(card.getByRole("button", { name: "Pause 1 h" })).toBeVisible();
});

test("plan timeline shows windows until the weekly reset, with a table view", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  await readLimits(page);
  await page.getByText(/^The plan until/).click();
  const card = page.getByRole("region", { name: /Plan until the weekly reset/ });
  await expect(card.getByRole("cell", { name: "Today" })).toBeVisible();
  await expect(card.getByRole("list", { name: "Legend" })).toContainText("Planned for agents");
  await expect(card.getByTestId("plan-stats")).toContainText("Allowed now");
  await card.getByRole("button", { name: "Table" }).click();
  await expect(card.getByRole("cell", { name: "now", exact: true })).toBeVisible();
});

test("working hours are validated and saved", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  await page.goto("/settings");
  const card = page.getByRole("region", { name: "Your working hours" });
  const input = card.getByLabel(/When you usually use Claude/);
  await input.fill("whenever");
  await card.getByRole("button", { name: "Save" }).click();
  await expect(card.getByRole("alert")).toContainText("not a range");
  await input.fill("mon-fri 09:00-18:00");
  await card.getByRole("button", { name: "Save" }).click();
  await expect(card.getByText(/Template: mon-fri 09:00-18:00 \(45 h a week\)/)).toBeVisible();
  await card.getByRole("button", { name: "Remove" }).click();
  await expect(card.getByText(/No template/)).toBeVisible();
});

test("automatic runs are off by default and can be switched", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  await page.goto("/settings");
  const card = page.getByRole("region", { name: "Agent runs" });
  await expect(card.getByTestId("control-headline")).toContainText("Automatic runs are off");
  await card.getByRole("button", { name: "Turn automatic runs on" }).click();
  await expect(card.getByRole("button", { name: "Turn automatic runs off" })).toBeVisible();
  await card.getByRole("button", { name: "Turn automatic runs off" }).click();
  await expect(card.getByTestId("control-headline")).toContainText("Automatic runs are off");
});

test("the weekly target can be raised to 100 and back", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  await page.goto("/settings");
  const card = page.getByRole("region", { name: "Weekly target" });
  await expect(card.getByRole("radio", { name: "90%" })).toHaveAttribute("aria-checked", "true");
  await card.getByRole("radio", { name: "100%" }).click();
  await expect(card.getByRole("radio", { name: "100%" })).toHaveAttribute("aria-checked", "true");
  await expect(card.getByText(/48 h before the weekly reset/)).toBeVisible();
  await card.getByRole("radio", { name: "90%" }).click();
  await expect(card.getByText("Agents never take the week past 90%.")).toBeVisible();
});

test("the forecast risk is cautious by default and can be switched", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  await page.goto("/settings");
  const card = page.getByRole("region", { name: "Weekly target" });
  const group = card.getByRole("radiogroup", { name: "Forecast" });
  await expect(group.getByRole("radio", { name: "Cautious" })).toHaveAttribute("aria-checked", "true");
  await group.getByRole("radio", { name: "Balanced" }).click();
  await expect(group.getByRole("radio", { name: "Balanced" })).toHaveAttribute("aria-checked", "true");
  await expect(card.getByText(/75th-percentile week/)).toBeVisible();
  await page.reload();
  const again = page.getByRole("region", { name: "Weekly target" }).getByRole("radiogroup", { name: "Forecast" });
  await expect(again.getByRole("radio", { name: "Balanced" })).toHaveAttribute("aria-checked", "true");
  await again.getByRole("radio", { name: "Cautious" }).click();
  await expect(again.getByRole("radio", { name: "Cautious" })).toHaveAttribute("aria-checked", "true");
});

test("runs while you work and parallel runs are opt-in settings", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  await page.goto("/settings");
  const card = page.getByRole("region", { name: "Agent runs" });
  const keep = card.getByRole("checkbox", { name: /Keep running while I work/ });
  await expect(keep).not.toBeChecked();
  await keep.click(); // the box follows the server's answer
  await expect(keep).toBeChecked();
  await expect(card.getByText(/your own use counts against every run's hard stop/)).toBeVisible();
  const runs = card.getByRole("combobox", { name: /Runs at once/ });
  await expect(runs).toHaveValue("1");
  await runs.selectOption("2");
  await expect(runs).toHaveValue("2");
  await page.reload();
  await expect(card.getByRole("checkbox", { name: /Keep running while I work/ })).toBeChecked();
  await expect(card.getByRole("combobox", { name: /Runs at once/ })).toHaveValue("2");
  // Back to the defaults, so other tests see a fresh state.
  await card.getByRole("checkbox", { name: /Keep running while I work/ }).click();
  await expect(card.getByRole("checkbox", { name: /Keep running while I work/ })).not.toBeChecked();
  await card.getByRole("combobox", { name: /Runs at once/ }).selectOption("1");
  await expect(card.getByRole("combobox", { name: /Runs at once/ })).toHaveValue("1");
});

test("the inbox is reachable from the nav and by shortcut", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: /Inbox/ }).click();
  await expect(page.getByRole("heading", { name: "Inbox" })).toBeVisible();
  await expect(page.getByText("No open questions.")).toBeVisible();
  await page.keyboard.press("g");
  await page.keyboard.press("d");
  await expect(page).toHaveURL(/\/$/);
  await page.keyboard.press("g");
  await page.keyboard.press("i");
  await expect(page).toHaveURL(/\/inbox$/);
});

test("phone card explains how to set up Telegram", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  await page.goto("/settings");
  const card = page.getByRole("region", { name: "Phone (Telegram)" });
  await expect(card).toContainText("surplus telegram token");
  await expect(card.getByRole("button", { name: "Get a pairing code" })).toHaveCount(0);
  await card.getByRole("button", { name: "Send a test message" }).click();
  await expect(card.getByRole("alert")).toContainText("Not sent: no bot token is stored");
});

test("the cost model history says when there is no fit yet", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  await page.goto("/settings");
  const card = page.getByRole("region", { name: /Cost model history/ });
  await expect(card).toContainText("No fit yet");
  await expect(card.getByRole("button", { name: "Table" })).toHaveCount(0);
});

test("the dashboard says what idle agents wait on you for, with links", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  // The real server: automatic runs are off, so nothing waits on the user.
  await expect(page.getByTestId("control-headline")).toBeVisible();
  await expect(page.getByText(/Agents are idle/)).toHaveCount(0);

  // The dispatcher only reports idle agents from its minute loop, so the counts are put in its real answer here.
  const waiting = { review: 0, answer: 0, proposed: 3, review_runs: [], proposed_projects: ["demo"] };
  await page.route("**/api/control", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), waiting } });
  });
  await page.goto("/");
  const needs = page.getByRole("region", { name: "Needs you" });
  await expect(needs).toContainText("Agents are idle: they wait on you.");
  await expect(needs).toContainText("3 proposed tasks");
  await needs.getByRole("link", { name: "Decide" }).click();
  await expect(page).toHaveURL(/\/projects\/demo\/backlog\/proposals$/);
});

test("days off for the forecast can be added and removed", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  await page.goto("/settings");
  const card = page.getByRole("region", { name: "Days off and calendar" });
  await card.getByLabel("First day off").fill("2026-12-24");
  await card.getByLabel("Last day off").fill("2026-12-26");
  await card.getByRole("button", { name: "Add days off" }).click();
  await expect(card.getByText("2026-12-24 to 2026-12-26")).toBeVisible();
  await expect(card.getByText("surplus calendar url --on-demand")).toBeVisible();
  await card.getByRole("button", { name: "Remove 2026-12-24 to 2026-12-26" }).click();
  await expect(card.getByText("2026-12-24 to 2026-12-26")).toBeHidden();
});
