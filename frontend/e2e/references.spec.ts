import { expect, test, type Page } from "@playwright/test";
import { existsSync, readdirSync, readFileSync, writeFileSync } from "node:fs";

const E2E = "/tmp/surplus-e2e";
const token = () => readFileSync(`${E2E}/config/api_token`, "utf8").trim();
const PDF = Buffer.from("%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n");

async function signIn(page: Page): Promise<string> {
  await page.goto(`/auth?token=${token()}`);
  return (await page.context().cookies()).find((c) => c.name === "surplus_csrf")!.value;
}

/** A picture and a short video, made by the browser itself. */
async function draw(page: Page): Promise<{ png: Buffer; webm: Buffer }> {
  const [png, webm] = await page.evaluate(async () => {
    const canvas = document.createElement("canvas");
    [canvas.width, canvas.height] = [320, 180];
    const ctx = canvas.getContext("2d")!;
    const paint = (x: number) => {
      ctx.fillStyle = "#1f6fc9";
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
  });
  return { png: Buffer.from(png!, "base64"), webm: Buffer.from(webm!, "base64") };
}

/** A file on the clipboard or under the mouse, as the browser hands it to the page. */
const give = (page: Page, how: "drop" | "paste", selector: string, name: string, data: Buffer) =>
  page.evaluate(
    ([how, selector, name, base64]) => {
      const bytes = Uint8Array.from(atob(base64!), (c) => c.charCodeAt(0));
      const transfer = new DataTransfer();
      transfer.items.add(new File([bytes], name!, { type: "image/png" }));
      const init = { bubbles: true, cancelable: true };
      const event =
        how === "drop"
          ? new DragEvent("drop", { ...init, dataTransfer: transfer })
          : new ClipboardEvent("paste", { ...init, clipboardData: transfer });
      document.querySelector(selector!)!.dispatchEvent(event);
    },
    [how, selector, name, data.toString("base64")],
  );

test("add, view, describe and remove reference files of a project and a task", async ({ page }) => {
  const csrf = await signIn(page);
  const post = (url: string, data: unknown) => page.request.post(url, { headers: { "x-csrf-token": csrf }, data });
  expect((await post("/api/projects", { name: "Reference Target", description: "Has a menu." })).status()).toBe(201);
  const dir = `${E2E}/projects/reference-target/.surplus/references`;
  const { png, webm } = await draw(page);

  await page.goto("/projects/reference-target");
  await page.getByRole("navigation", { name: "Project sections" }).getByRole("link", { name: "References" }).click();
  const box = page.getByRole("group", { name: "Add files for the project" });
  const choosing = page.waitForEvent("filechooser");
  await box.getByRole("button", { name: "Choose files" }).click();
  await (await choosing).setFiles([
    { name: "move.webm", mimeType: "video/webm", buffer: webm },
    { name: "plan.pdf", mimeType: "application/pdf", buffer: PDF },
    { name: "fake.png", mimeType: "image/png", buffer: Buffer.from("not a picture") },
  ]);
  await expect(page.getByRole("alert")).toContainText("fake.png was refused: its content is not png");
  await page.getByRole("button", { name: "Dismiss: fake.png" }).click();
  await give(page, "drop", ".file-drop", "menu.png", png);
  await give(page, "paste", "body", "image.png", png);

  const files = page.getByRole("list", { name: "Files for the project" });
  for (const name of ["menu.png", "screenshot.png"]) {
    await expect.poll(() => files.getByAltText(name).evaluate((i: HTMLImageElement) => i.naturalWidth), name).toBe(320);
  }
  const video = files.locator("video");
  await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.readyState)).toBeGreaterThan(0);
  await video.evaluate((v: HTMLVideoElement) => v.play());
  await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.currentTime)).toBeGreaterThan(0);
  const pdf = await page.request.get((await files.getByRole("link", { name: "Open plan.pdf" }).getAttribute("href"))!);
  expect([pdf.headers()["content-type"], pdf.headers()["content-disposition"]]).toEqual(["application/pdf", 'inline; filename="plan.pdf"']);
  expect(readdirSync(dir).filter((n) => !n.startsWith(".")).sort()).toEqual(["menu.png", "move.webm", "plan.pdf", "screenshot.png"]);

  await files.getByLabel("Note for menu.png").fill("Use this menu");
  await files.getByRole("button", { name: "Save note for menu.png" }).click();
  await expect(files.getByRole("button", { name: "Save note for menu.png" })).toHaveCount(0);
  expect(readFileSync(`${dir}/.menu.png.note`, "utf8")).toBe("Use this menu\n");

  page.once("dialog", (d) => void d.dismiss());
  await files.getByRole("button", { name: "Remove screenshot.png" }).click();
  await expect(files.getByAltText("screenshot.png")).toBeVisible();
  page.once("dialog", (d) => void d.accept());
  await files.getByRole("button", { name: "Remove screenshot.png" }).click();
  await expect(files.getByAltText("screenshot.png")).toHaveCount(0);
  expect(existsSync(`${dir}/screenshot.png`)).toBe(false);

  // A file copied in by hand shows up without a reload.
  writeFileSync(`${dir}/notes.txt`, "By hand\n");
  await expect(files.getByRole("link", { name: "Open notes.txt" })).toBeVisible();

  expect((await post("/api/projects/reference-target/backlog/tasks", { tasks: [{ title: "Draw the menu" }] })).ok()).toBe(true);
  await page.goto("/projects/reference-target/backlog");
  await page.getByRole("button", { name: "Files for T-001: 0" }).click();
  await give(page, "drop", ".file-drop", "sketch.png", png);
  await expect(page.getByRole("button", { name: "Files for T-001: 1" })).toBeVisible();
  await expect(page.getByRole("list", { name: "Files for T-001" }).getByAltText("sketch.png")).toBeVisible();
  expect(existsSync(`${dir}/T-001/sketch.png`)).toBe(true);
});

test("on a phone the camera is offered, and nothing is wider than the screen", async ({ page, browser }) => {
  const csrf = await signIn(page);
  const { png } = await draw(page);
  const headers = { "x-csrf-token": csrf };
  const created = await page.request.post("/api/projects", { headers, data: { name: "Phone Target", description: "Photos." } });
  expect(created.status()).toBe(201);
  await page.request.post("/api/projects/phone-target/backlog/tasks", { headers, data: { tasks: [{ title: "Draw the menu" }] } });
  await page.goto("/projects/phone-target/references");
  await expect(page.getByRole("button", { name: "Take a photo" })).toBeHidden(); // a PC

  const context = await browser.newContext({ hasTouch: true, isMobile: true, viewport: { width: 390, height: 844 } });
  const phone = await context.newPage();
  await signIn(phone);
  await phone.goto("/projects/phone-target/backlog");
  await phone.getByRole("button", { name: "Files for T-001: 0" }).tap();
  const choosing = phone.waitForEvent("filechooser");
  await phone.getByRole("button", { name: "Take a photo" }).tap();
  await (await choosing).setFiles({ name: "image.png", mimeType: "image/png", buffer: png });
  await expect(phone.getByRole("list", { name: "Files for T-001" }).getByAltText("image.png")).toBeVisible();
  expect(await phone.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await phone.goto("/projects/phone-target/references");
  await expect(phone.getByAltText("image.png")).toBeVisible();
  expect(await phone.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await context.close();
});

test("the wizard adds files, and a failed upload does not lose the project", async ({ page }) => {
  await signIn(page);
  const { png } = await draw(page);
  await page.goto("/projects/new");
  await page.getByLabel("Project name").fill("Wizard Files");
  for (let i = 0; i < 4; i++) await page.getByRole("button", { name: "Next" }).click();
  await give(page, "drop", ".file-drop", "logo.png", png);
  await give(page, "drop", ".file-drop", "broken.png", Buffer.from("not a picture"));
  await page.getByLabel("Note for logo.png").fill("Our logo");
  await page.getByRole("button", { name: "Create project" }).click();

  await expect(page).toHaveURL(/\/projects\/wizard-files\/references$/);
  await expect(page.getByRole("heading", { name: "Wizard Files", level: 1 })).toBeVisible();
  await expect(page.getByLabel("Note for logo.png")).toHaveValue("Our logo");
  await expect(page.getByRole("alert")).toContainText("broken.png was refused");
  await expect(page.getByRole("button", { name: "Try again: broken.png" })).toBeVisible();
  const dir = `${E2E}/projects/wizard-files/.surplus`;
  expect(existsSync(`${dir}/project.md`)).toBe(true);
  expect(existsSync(`${dir}/references/logo.png`)).toBe(true);
  expect(existsSync(`${dir}/references/broken.png`)).toBe(false);
});
