import { expect, test } from "@playwright/test";
import { appendFileSync, existsSync, readFileSync } from "node:fs";

const E2E = "/tmp/surplus-e2e";
const token = () => readFileSync(`${E2E}/config/api_token`, "utf8").trim();

test.describe.configure({ mode: "serial" });

test("wizard creates a project with correct files on disk", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  await page.goto("/projects/new");
  await page.getByLabel("Project name").fill("Chart Maker");
  await page.getByRole("button", { name: "Next" }).click();
  await page.getByLabel("One paragraph").fill("Turns CSV files into charts.");
  await page.getByRole("button", { name: "Next" }).click();
  await page.getByLabel("Goal 1 title").fill("Ship a CLI");
  await page.getByLabel("Goal 1 acceptance criteria").fill("prints help\nexits 0 on success");
  await page.getByRole("button", { name: "Next" }).click();
  await page.getByRole("button", { name: "Next" }).click();
  await page.getByRole("button", { name: "Create project" }).click();

  await expect(page).toHaveURL(/\/projects\/chart-maker$/);
  await expect(page.getByRole("heading", { name: "Chart Maker", level: 1 })).toBeVisible();

  const dir = `${E2E}/projects/chart-maker`;
  expect(existsSync(`${dir}/.git`)).toBe(true);
  const project = readFileSync(`${dir}/.surplus/project.md`, "utf8");
  expect(project).toContain("id: chart-maker\nname: Chart Maker\n");
  expect(project).toContain("Turns CSV files into charts.");
  const goals = readFileSync(`${dir}/.surplus/goals.md`, "utf8");
  expect(goals).toContain("## G1. Ship a CLI\n\nAcceptance:\n- prints help\n- exits 0 on success\n");
});

test("backlog: add a task, complete it, and find it under Done", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  await page.goto("/projects/chart-maker/backlog");
  await page.getByLabel("New task").fill("Parse CSV headers");
  await page.getByLabel("Acceptance (optional)").fill("headers become series names");
  await page.getByRole("button", { name: "Add", exact: true }).click();
  await expect(page.getByText("Parse CSV headers")).toBeVisible();
  await page.getByLabel("Mark T-001 done").click();
  await expect(page.getByRole("status").filter({ hasText: "T-001 is now under Done." })).toBeVisible();
  await expect(page.getByText("Parse CSV headers")).toHaveCount(0);
  await page.getByRole("navigation", { name: "Backlog lists" }).getByRole("link", { name: "Done" }).click();
  await expect(page).toHaveURL(/\/projects\/chart-maker\/backlog\/done$/);
  await expect(page.getByLabel("Mark T-001 not done")).toBeChecked();
  const backlog = readFileSync(`${E2E}/projects/chart-maker/.surplus/backlog.md`, "utf8");
  expect(backlog).toContain("- [x] T-001 (P2) Parse CSV headers — acceptance: headers become series names\n");
});

test("an edit in an external editor shows up within 2 s", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  await page.goto("/projects/chart-maker/backlog");
  await expect(page.getByText("Nothing is waiting to run")).toBeVisible();
  appendFileSync(`${E2E}/projects/chart-maker/.surplus/backlog.md`, "- [ ] T-002 (P1, ~S) Edited outside the UI\n");
  await expect(page.getByText("Edited outside the UI")).toBeVisible({ timeout: 2000 });
});

test("a proposal has its own list until it is accepted", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  await page.goto("/projects/chart-maker/backlog");
  const file = `${E2E}/projects/chart-maker/.surplus/backlog.md`;
  appendFileSync(file, "- [ ] T-003 (P2, ~S, proposed) Suggested by an agent\n");
  const lists = page.getByRole("navigation", { name: "Backlog lists" });
  await expect(lists.getByRole("link", { name: "Proposals" })).toContainText("1");
  await expect(page.getByText("Suggested by an agent")).toHaveCount(0);
  await lists.getByRole("link", { name: "Proposals" }).click();
  await expect(page.getByText("Suggested by an agent")).toBeVisible();
  await page.getByRole("button", { name: "Accept", exact: true }).click();
  await expect(page.getByText("No proposals.")).toBeVisible();
  await lists.getByRole("link", { name: "To do" }).click();
  await expect(page.getByText("Suggested by an agent")).toBeVisible();
  expect(readFileSync(file, "utf8")).toContain("- [ ] T-003 (P2, ~S) Suggested by an agent\n");
});

test("several proposals are accepted or deleted at once", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  await page.goto("/projects/chart-maker/backlog/proposals");
  const file = `${E2E}/projects/chart-maker/.surplus/backlog.md`;
  const before = readFileSync(file, "utf8");
  appendFileSync(file, [4, 5, 6, 7].map((n) => `- [ ] T-00${n} (P2, proposed) Idea ${n}\n`).join(""));
  await page.getByLabel("Select T-004").check();
  await page.getByLabel("Select T-006").check();
  await page.getByRole("button", { name: "Accept selected" }).click();
  await expect(page.getByRole("status").filter({ hasText: "2 proposals are now under To do." })).toBeVisible();
  await page.getByLabel("Select all").check();
  page.once("dialog", (d) => void d.accept());
  await page.getByRole("button", { name: "Delete selected" }).click();
  await expect(page.getByText("No proposals.")).toBeVisible();
  expect(readFileSync(file, "utf8")).toBe(`${before}- [ ] T-004 (P2) Idea 4\n- [ ] T-006 (P2) Idea 6\n`);
});

test("run panel runs a preflight and refuses to start when something is missing", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  await page.goto("/projects/chart-maker/runs");
  await expect(page.getByText("No runs yet")).toBeVisible();
  await page.goto("/projects/chart-maker/backlog");
  await page.getByRole("button", { name: "Run", exact: true }).first().click();
  const panel = page.getByRole("group", { name: "Run T-002" });
  // The e2e config has no setup token, so preflight must list it as a problem.
  await expect(panel.getByRole("alert", { name: "Problems" })).toContainText("CLAUDE_CODE_OAUTH_TOKEN");
  await expect(panel.getByRole("button", { name: "Start run on T-002" })).toBeDisabled();
});

test("a task can wait for another one, chosen in the backlog", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  const file = `${E2E}/projects/chart-maker/.surplus/backlog.md`;
  appendFileSync(file, "- [ ] T-050 (P2, ~S) Draw the axes\n- [ ] T-051 (P2) After the axes are merged: draw a legend\n");
  await page.goto("/projects/chart-maker/backlog");
  const row = page.getByRole("listitem").filter({ hasText: "draw a legend" });
  await expect(row.getByText("The title suggests that this waits for other work.")).toBeVisible();
  await row.getByRole("button", { name: "Choose what T-051 waits for" }).click();
  await row.getByLabel("Add a task that T-051 waits for").selectOption("T-050");
  await expect(row.getByText("Waits for T-050 (not done yet)")).toBeVisible();
  await expect(row.getByText("The title suggests")).toHaveCount(0);
  expect(readFileSync(file, "utf8")).toContain("- [ ] T-051 (P2, after T-050) After the axes are merged: draw a legend\n");
  await page.getByLabel("New task").fill("Colour the legend");
  await page.getByRole("button", { name: "Choose what it waits for" }).click();
  await page.getByLabel("Add a task it waits for").selectOption("T-051");
  await page.getByRole("button", { name: "Add", exact: true }).click();
  await expect(page.getByText("Waits for T-051 (not done yet)")).toBeVisible();
  await page.getByLabel("Mark T-050 done").click();
  await expect(row.getByText("After T-050 (done)")).toBeVisible();
});

test("a broken backlog line is reported with its line number", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  await page.goto("/projects/chart-maker/backlog");
  appendFileSync(`${E2E}/projects/chart-maker/.surplus/backlog.md`, "- [ ] T-3 broken\n");
  await expect(page.getByRole("alert").filter({ hasText: "backlog.md" }).first()).toContainText("line");
});

test("the order of the tasks is suggested, and stored with one click", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  const made = await page.request.get("/api/projects");
  expect(made.ok()).toBe(true);
  await page.goto("/projects/new");
  await page.getByLabel("Project name").fill("Order Demo");
  for (let i = 0; i < 4; i++) await page.getByRole("button", { name: "Next" }).click();
  await page.getByRole("button", { name: "Create project" }).click();
  await expect(page).toHaveURL(/\/projects\/order-demo$/);
  const file = `${E2E}/projects/order-demo/.surplus/backlog.md`;
  appendFileSync(file, "- [ ] T-001 (P2) Read the file\n- [ ] T-002 (P1) Draw a chart\n- [ ] T-003 (P2) Draw the chart of the file\n");
  await page.goto("/projects/order-demo/backlog");
  await page.getByRole("button", { name: "Suggest the order" }).click();
  const found = page.getByRole("region", { name: "Suggested order" });
  await expect(found).toContainText("It draws what T-001 reads.");
  await expect(found).toContainText("Probably the same task twice");
  expect(readFileSync(file, "utf8")).not.toContain("after T-001) Draw");
  await page.getByRole("button", { name: "Use this link" }).click();
  await expect(page.getByText("Saved: agents now follow this order.")).toBeVisible();
  expect(readFileSync(file, "utf8")).toContain("- [ ] T-002 (P1, after T-001) Draw a chart\n");
});
