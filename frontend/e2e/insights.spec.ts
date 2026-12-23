import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";

const token = () => readFileSync("/tmp/surplus-e2e/config/api_token", "utf8").trim();

test("insights are reachable from the nav and by shortcut, and say when there are no runs", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Insights" }).click();
  await expect(page.getByRole("heading", { name: "Insights", level: 1 })).toBeVisible();
  // The real server: this isolated backend has never run an agent.
  await expect(page.getByText("No agent runs in the last 8 weeks.")).toBeVisible();
  await page.getByLabel("Show").selectOption("4");
  await expect(page.getByText("No agent runs in the last 4 weeks.")).toBeVisible();
  await page.goto("/");
  await expect(page.getByTestId("control-headline")).toBeVisible();
  await page.keyboard.press("g");
  await page.keyboard.press("n");
  await expect(page).toHaveURL(/\/insights$/);
});

test("insights show agent work per project and week, with a table view", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  // A run needs Podman, so one project's work is put in the real answer here.
  await page.route("**/api/insights?*", async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    const work = { ...body.total, runs: 4, merged: 2, discarded: 1, open: 1, spent_pct: 30, merged_share: 2 / 3, spent_per_merged: 15 };
    const weeks = [...body.by_week.slice(0, -1), work];
    const projects = [{ project_id: "demo", name: "Demo", total: work, weeks }];
    await route.fulfill({ response, json: { ...body, total: work, by_week: weeks, projects } });
  });
  await page.goto("/insights");
  await expect(page.getByLabel("All projects")).toContainText("2 merged · 1 discarded (33%)");
  const card = page.getByRole("region", { name: /Agent work per week/ });
  await expect(card.locator(".recharts-bar-rectangle path")).toHaveCount(1);
  await card.getByRole("button", { name: "Table" }).click();
  await expect(card.getByRole("row", { name: /^Demo 4 2 \(67%\) 1 \(33%\) 30\.0 pp 15\.0 pp 1 open/ })).toHaveCount(2);
});

test("insights show how full each week got, with a table view", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  await page.goto("/insights");
  const card = page.getByRole("region", { name: /Weekly limit used/ });
  // The real server: the recorded reading's reset has long passed, so it belongs to no week.
  await expect(card.getByText("No reading of the weekly limit in this period yet.")).toBeVisible();
  const week = (start: string, end: string, current: boolean, used_pct: number, split: object) => ({
    start, end, current, used_pct, split, last_reading_at: end, may_be_higher: false,
  });
  const weeks = [
    week("2026-11-06T09:00:00Z", "2026-11-13T09:00:00Z", false, 80, { manual: 30, agent: 40, invisible: 10 }),
    week("2026-11-13T09:00:00Z", "2026-11-20T09:00:00Z", true, 20, { manual: 20, agent: 0, invisible: 0 }),
  ];
  await page.route("**/api/insights/utilisation?*", (route) => route.fulfill({ json: { weeks, average_used_pct: 80 } }));
  await page.reload();
  await expect(card.getByText("The finished week ended at 80%.")).toBeVisible();
  await expect(card.locator(".recharts-bar-rectangle path")).toHaveCount(4);
  await expect(card.locator(".recharts-label-list").getByText("80%")).toBeVisible();
  await card.getByRole("button", { name: "Table" }).click();
  await expect(card.getByRole("row", { name: /\(so far\) 20% 20\.0% 0\.0% 0\.0%$/ })).toHaveCount(1);
});
