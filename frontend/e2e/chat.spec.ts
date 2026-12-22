import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";

const E2E = "/tmp/surplus-e2e";
const token = () => readFileSync(`${E2E}/config/api_token`, "utf8").trim();

test("help chat: ask on a project page, apply the drafted goals, undo", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  const csrf = (await page.context().cookies()).find((c) => c.name === "surplus_csrf")!.value;
  const created = await page.request.post("/api/projects", {
    headers: { "x-csrf-token": csrf },
    data: { name: "Chat Target", description: "Plots things.", goals: [{ title: "Old goal" }] },
  });
  expect(created.status()).toBe(201);
  const goalsFile = `${E2E}/projects/chat-target/.surplus/goals.md`;
  const before = readFileSync(goalsFile, "utf8");

  await page.goto("/projects/chat-target");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  const chat = page.getByRole("region", { name: "Ask about Surplus" });
  await chat.getByLabel("Question").fill("Write goals for this project");
  await chat.getByLabel("Question").press("Enter");

  await expect(chat.getByText("Here is a draft.")).toBeVisible();
  await expect(chat.getByText("Looked at 1 thing")).toBeVisible();
  await chat.getByRole("radio", { name: "Changes" }).click();
  await expect(chat.getByText("- ## G1. Old goal")).toBeVisible();
  await chat.getByRole("button", { name: "Apply to goals.md" }).click();
  await expect(chat.getByText("Applied.")).toBeVisible();
  expect(readFileSync(goalsFile, "utf8")).toContain("## G1. Render a chart from a CSV file");

  await chat.getByRole("button", { name: "Undo" }).click();
  await expect(chat.getByRole("button", { name: "Apply to goals.md" })).toBeVisible();
  expect(readFileSync(goalsFile, "utf8")).toBe(before);

  // The conversation survives a reload; the panel stays open.
  await page.reload();
  await expect(page.getByRole("region", { name: "Ask about Surplus" }).getByText("Here is a draft.")).toBeVisible();
});

test("help chat: add drafted tasks to the backlog, once", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  const csrf = (await page.context().cookies()).find((c) => c.name === "surplus_csrf")!.value;
  const created = await page.request.post("/api/projects", {
    headers: { "x-csrf-token": csrf },
    data: { name: "Task Target", description: "Plots things." },
  });
  expect(created.status()).toBe(201);
  const backlog = () => readFileSync(`${E2E}/projects/task-target/.surplus/backlog.md`, "utf8");

  await page.goto("/projects/task-target");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  const chat = page.getByRole("region", { name: "Ask about Surplus" });
  await chat.getByLabel("Question").fill("Suggest the next tasks");
  await chat.getByLabel("Question").press("Enter");

  await chat.getByRole("checkbox", { name: /Export the chart as PNG/ }).uncheck();
  expect(backlog()).not.toContain("T-001 (P1");
  await chat.getByRole("button", { name: "Add 1 task to the backlog" }).click();
  await expect(chat.getByText("In the backlog as T-001")).toBeVisible();
  expect(backlog()).toContain("- [ ] T-001 (P1, ~S) Read a CSV file — acceptance: a header row gives the names\n");
  expect(backlog()).not.toContain("PNG");

  await page.reload();
  await expect(page.getByRole("checkbox", { name: /Read a CSV file/ })).toBeDisabled();
});
