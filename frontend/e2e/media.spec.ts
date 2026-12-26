import { expect, test, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";

const E2E = "/tmp/surplus-e2e";
const token = () => readFileSync(`${E2E}/config/api_token`, "utf8").trim();

/** A page from an agent that tries to reach the dashboard, and shows what it got. */
const HOSTILE = `<!doctype html><title>x</title><body><p id="out">no scripts</p><script>
  const tried = (f) => { try { return String(f()); } catch (e) { return e.name; } };
  document.getElementById("out").textContent =
    ["scripts run", tried(() => document.cookie), tried(() => parent.document.title), tried(() => localStorage.length)].join(" | ");
</script>`;

/** A picture and a half-second video, made by the browser itself. */
async function draw(page: Page, color: string): Promise<{ png: Buffer; webm: Buffer }> {
  const [png, webm] = await page.evaluate(async (color) => {
    const canvas = document.createElement("canvas");
    [canvas.width, canvas.height] = [320, 180];
    const ctx = canvas.getContext("2d")!;
    const paint = (x: number) => {
      ctx.fillStyle = color;
      ctx.fillRect(0, 0, 320, 180);
      ctx.fillStyle = "white";
      ctx.fillRect(x, 20, 60, 20);
    };
    paint(20);
    const base64 = async (b: Blob) => btoa(Array.from(new Uint8Array(await b.arrayBuffer()), (c) => String.fromCharCode(c)).join(""));
    const png = await new Promise<Blob>((done) => canvas.toBlob((b) => done(b!)));
    const recorder = new MediaRecorder(canvas.captureStream(20), { mimeType: "video/webm" });
    const parts: Blob[] = [];
    recorder.ondataavailable = (e) => parts.push(e.data);
    const stopped = new Promise((done) => (recorder.onstop = done));
    recorder.start();
    for (let i = 0; i < 10; i++) {
      paint(20 + i * 10);
      await new Promise((r) => setTimeout(r, 50));
    }
    recorder.stop();
    await stopped;
    return [await base64(png), await base64(new Blob(parts))];
  }, color);
  return { png: Buffer.from(png!, "base64"), webm: Buffer.from(webm!, "base64") };
}

test("files of a run show with its question, on the review page and on the run page", async ({ page }) => {
  await page.goto(`/auth?token=${token()}`);
  const csrf = (await page.context().cookies()).find((c) => c.name === "surplus_csrf")!.value;
  const created = await page.request.post("/api/projects", {
    headers: { "x-csrf-token": csrf },
    data: { name: "Media Target", description: "Has a menu." },
  });
  expect(created.status()).toBe(201);

  const top = await draw(page, "#1f6fc9");
  const side = await draw(page, "#0a7a5a");
  const question = {
    id: "Q1", text: "Which menu?", options: ["A At the top", "B At the side"], recommended: "A",
    media: [
      { file: "top.png", caption: "The menu at the top", option: "A At the top" },
      { file: "side.png", caption: "The menu at the side", option: "B At the side" },
      { file: "deck.html", caption: "The options explained", option: null },
    ],
  };
  const report = {
    summary: "Drew two menus.",
    media: [{ file: "move.webm", caption: "The menu opens" }, { file: "gone.png", caption: "An old picture" }, { file: "deck.html", caption: "Slides" }],
  };
  const run = execFileSync("uv", ["run", "--no-sync", "python", "e2e/seed_run.py", `${E2E}/data/surplus.sqlite3`, "media-target", JSON.stringify(report)], {
    encoding: "utf8",
  }).trim();
  const dir = `${E2E}/projects/media-target/.surplus/runs/media/r${run}`;
  mkdirSync(dir, { recursive: true });
  for (const [name, data] of Object.entries({ "top.png": top.png, "side.png": side.png, "move.webm": top.webm, "deck.html": HOSTILE })) {
    writeFileSync(`${dir}/${name}`, data);
  }
  // Other tests expect an empty Inbox, so the question is put in the answer for this page only. Its files are real.
  const asked = {
    ...question, question_id: "Q1", project_id: "media-target", project_name: "Media Target", run_id: Number(run),
    task_id: "T-001", task_title: "Design the menu", asked_at: new Date().toISOString(),
  };
  await page.route("**/api/inbox", (route) => route.fulfill({ json: [asked] }));
  const answers: unknown[] = [];
  await page.route("**/api/inbox/answer", (route) => {
    answers.push(route.request().postDataJSON());
    return route.fulfill({ json: [] });
  });

  await page.goto("/inbox");
  const a = page.getByAltText("The menu at the top");
  const b = page.getByAltText("The menu at the side");
  for (const img of [a, b]) await expect.poll(() => img.evaluate((i: HTMLImageElement) => i.naturalWidth)).toBe(320);
  const [boxA, boxB] = [(await a.boundingBox())!, (await b.boundingBox())!];
  expect(boxB.x).toBeGreaterThan(boxA.x + boxA.width); // side by side
  expect(boxB.y).toBe(boxA.y);

  // The agent's page runs, but gets nothing from the dashboard.
  const frame = page.frameLocator('iframe[title="The options explained"]');
  await expect(frame.first().locator("#out")).toHaveText("scripts run | SecurityError | SecurityError | SecurityError");
  await page.getByRole("button", { name: "Full screen: The options explained" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.frameLocator("iframe").locator("#out")).toContainText("scripts run | SecurityError");
  expect((await dialog.boundingBox())!.width).toBe(page.viewportSize()!.width);
  await dialog.getByRole("button", { name: "Close" }).click();
  await expect(dialog).toHaveCount(0);

  await page.setViewportSize({ width: 390, height: 844 });
  const [lowA, lowB] = [(await a.boundingBox())!, (await b.boundingBox())!];
  expect(lowB.x).toBe(lowA.x); // stacked on a phone
  expect(lowB.y).toBeGreaterThan(lowA.y + lowA.height);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await b.click();
  await expect(dialog.getByAltText("The menu at the side")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);

  await page.getByRole("button", { name: "B At the side" }).click();
  await expect(page.getByText("No open questions.")).toBeVisible();
  expect(answers).toEqual([{ project_id: "media-target", run_id: Number(run), question_id: "Q1", answer: "B At the side" }]);

  for (const url of [`/review/${run}`, `/runs/${run}`]) {
    await page.goto(url);
    const video = page.getByLabel("The menu opens");
    await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.readyState), url).toBeGreaterThan(0);
    expect(await video.evaluate((v: HTMLVideoElement) => [v.controls, v.paused]), url).toEqual([true, true]);
    await expect(page.getByText("gone.png is missing or cannot be shown.")).toBeVisible();
    await expect(page.frameLocator('iframe[title="Slides"]').locator("#out")).toContainText("scripts run");
  }
});
