import { expect, test } from "@playwright/test";
import { readFileSync, renameSync } from "node:fs";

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
  await expect(chat.getByText("and the project's source code")).toBeVisible();
  await expect(chat.getByRole("note")).toHaveCount(0); // its source code is readable (ADR 0050)
  await chat.getByLabel("Question").fill("Write goals for this project");
  await expect(chat.getByRole("button", { name: "Send" })).toBeEnabled();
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

  // The conversation survives a reload, but the panel waits until it is asked for.
  await page.reload();
  await expect(page.getByRole("heading", { name: "Chat Target", level: 1 })).toBeVisible();
  await expect(page.getByRole("region", { name: "Ask about Surplus" })).toHaveCount(0);
  await page.getByRole("button", { name: "Ask", exact: true }).click();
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
  await chat.getByRole("button", { name: /Plan a whole feature/ }).click();
  await expect(chat.getByLabel("Question")).toHaveValue("Plan this feature with me: ");
  await expect(chat.getByLabel("Question")).toBeFocused();
  await chat.getByLabel("Question").fill("Suggest the next tasks");
  await chat.getByRole("button", { name: "Send" }).click(); // waits until the chat can send

  await chat.getByRole("checkbox", { name: /Export the chart as PNG/ }).uncheck();
  expect(backlog()).not.toContain("- [ ] T-001 (P1, ~S) Read");
  await chat.getByRole("button", { name: "Add 1 task to the backlog" }).click();
  await expect(chat.getByText("In the backlog as T-001")).toBeVisible();
  expect(backlog()).toContain("- [ ] T-001 (P1, ~S) Read a CSV file — acceptance: a header row gives the names\n");
  expect(backlog()).not.toContain("PNG");
  expect(readFileSync(`${E2E}/projects/task-target/.surplus/decisions.md`, "utf8")).toMatch(
    /· T-001\n\n\*\*Question:\*\* Which separator\?\n\*\*Answer:\*\* A comma\n/,
  );

  await page.reload();
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  await expect(page.getByRole("checkbox", { name: /Read a CSV file/ })).toBeDisabled();
});

test("an old chat goes on when its Claude Code session is gone", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  await page.evaluate(() => {
    const answer = { role: "assistant", text: "An old answer.", tools: [], error: null, done: true, model: null };
    const chat = {
      projectId: null,
      sessionId: "11111111-2222-4333-8444-555555555555", // not a session the fake CLI knows
      model: "sonnet",
      messages: [{ role: "user", text: "An old question" }, answer],
      turnId: null,
      updatedAt: 1,
    };
    localStorage.setItem("surplus.chat.c.old", JSON.stringify(chat));
    localStorage.setItem("surplus.chat.current", "old");
  });
  await page.goto("/");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  const chat = page.getByRole("region", { name: "Ask about Surplus" });
  await expect(chat.getByText("An old answer.")).toBeVisible();
  const notice = chat.getByText("Claude continues from the messages above");
  await chat.getByLabel("Question").fill("What is the progress?");
  await chat.getByRole("button", { name: "Send" }).click(); // waits until the chat can send
  await expect(chat.getByText("Nothing is merged yet.")).toHaveCount(1);
  await expect(notice).toHaveCount(1);

  await chat.getByLabel("Question").fill("Any more progress?"); // resumes the new session
  await chat.getByRole("button", { name: "Send" }).click(); // waits until the chat can send
  await expect(chat.getByText("Nothing is merged yet.")).toHaveCount(2);
  await expect(notice).toHaveCount(1);
});

test("chat about a project from any page, find it back in the history, follow a link", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  const csrf = (await page.context().cookies()).find((c) => c.name === "surplus_csrf")!.value;
  const created = await page.request.post("/api/projects", {
    headers: { "x-csrf-token": csrf },
    data: { name: "Progress Target", description: "Plots things." },
  });
  expect(created.status()).toBe(201);

  await page.goto("/");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  const chat = page.getByRole("region", { name: "Ask about Surplus" });
  await expect(chat.getByRole("button", { name: "How are my projects doing?" })).toBeVisible(); // a choice made while it loads is reset
  await chat.getByLabel("What the chat is about").selectOption({ label: "Progress Target" });
  await chat.getByRole("button", { name: "What is the progress so far?" }).click();
  await expect(chat.getByText("Nothing is merged yet.")).toBeVisible();

  await chat.getByRole("button", { name: "New chat", exact: true }).click();
  await expect(chat.getByText("Nothing is merged yet.")).toHaveCount(0);
  await chat.getByRole("button", { name: "History" }).click();
  await chat.getByRole("button", { name: /^What is the progress so far/ }).click();
  await chat.getByRole("link", { name: "backlog" }).click();
  await expect(page).toHaveURL(/\/projects\/progress-target\/backlog$/);
  await expect(chat).toBeVisible();

  // On a phone the chat covers the page, so a link uncovers it.
  await page.setViewportSize({ width: 390, height: 844 });
  await chat.getByRole("link", { name: "backlog" }).click();
  await expect(chat).toHaveCount(0);
});

test("the phone shows the PC's chat, continues it, and deletes it everywhere", async ({ page, browser }) => {
  const open = async (p: typeof page) => {
    await p.goto(`/auth?token=${token()}`);
    await p.getByRole("button", { name: "Ask", exact: true }).click();
    return p.getByRole("region", { name: "Ask about Surplus" });
  };
  const pc = await open(page);
  await expect(pc.getByLabel("Question")).toBeFocused();
  await pc.getByLabel("Question").fill("Shared progress question");
  await expect(pc.getByRole("button", { name: "Send" })).toBeEnabled();
  await pc.getByLabel("Question").press("Enter");
  await expect(pc.getByText("Nothing is merged yet.")).toBeVisible();

  const context = await browser.newContext({ hasTouch: true, viewport: { width: 390, height: 844 } });
  const phone = await open(await context.newPage());
  await expect(phone.getByLabel("Question")).toBeVisible();
  await expect(phone.getByLabel("Question")).not.toBeFocused();
  await phone.getByRole("button", { name: "History" }).click();
  await phone.getByRole("button", { name: /^Shared progress question/ }).click();
  await expect(phone.getByText("Nothing is merged yet.")).toBeVisible();
  await expect(phone.getByLabel("Question")).not.toBeFocused();
  await phone.getByLabel("Question").fill("More progress please");
  await phone.getByRole("button", { name: "Send" }).click();
  await expect(pc.getByText("More progress please")).toBeVisible();

  await phone.getByRole("button", { name: "History" }).click();
  await phone.getByRole("button", { name: "Delete chat: Shared progress question" }).click();
  await expect(pc.getByText("That chat was deleted.")).toBeVisible();
  await context.close();
});

test("the chat says why source code cannot be read, and says nothing when it can", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  const csrf = (await page.context().cookies()).find((c) => c.name === "surplus_csrf")!.value;
  const create = async (data: Record<string, unknown>) => {
    const r = await page.request.post("/api/projects", { headers: { "x-csrf-token": csrf }, data });
    expect(r.status(), await r.text()).toBe(201);
  };
  // The folder the chat itself runs in is always readable.
  await create({ name: "Readable Source", mode: "existing", path: `${E2E}/surplus-src`, git_init: true });
  await create({ name: "Moved Source", description: "Was here." });
  const folder = `${E2E}/projects/moved-source`;
  renameSync(folder, `${E2E}/moved-source-elsewhere`);

  await page.goto("/projects/moved-source");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  const chat = page.getByRole("region", { name: "Ask about Surplus" });
  await expect(chat.getByRole("note")).toContainText(
    `the folder ${folder} does not exist. It may have been moved, renamed or deleted.`,
  );
  // The reasons are loaded now, so no line here means "readable", not "not known yet".
  await chat.getByLabel("What the chat is about").selectOption({ label: "Readable Source" });
  await expect(chat.getByText("What do you want to know about Readable Source?")).toBeVisible();
  await expect(chat.getByRole("note")).toHaveCount(0);
});
