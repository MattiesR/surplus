import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, createEvent, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api, type ProjectDetail, type Reference, type References } from "../api/client";
import { NewProject } from "../pages/NewProject";
import { ReferencesTab } from "./References";

const file = (name: string, over: Partial<Reference> = {}): Reference => ({
  name, task_id: null, media_type: "", size: 2048, modified_at: "2026-12-26T10:00:00Z", note: null, ...over,
});
const LIMITS = { project_bytes: 10_000, file_bytes: { ".png": 5000, ".mp4": 5000, ".pdf": 5000, ".md": 100 } };
const PROJECT = {
  id: "demo",
  backlog: [{ id: "T-001", title: "Menu", done: true }],
} as unknown as ProjectDetail;

/** Stands in for the browser's upload; a test decides how it goes on. */
class FakeXhr {
  static all: FakeXhr[] = [];
  upload: { onprogress?: (e: object) => void } = {};
  onload?: () => void;
  onerror?: () => void;
  onabort?: () => void;
  status = 0;
  statusText = "";
  responseText = "";
  url = "";
  body: File | null = null;
  aborted = false;
  constructor() {
    FakeXhr.all.push(this);
  }
  open(_method: string, url: string) {
    this.url = url;
  }
  setRequestHeader() {}
  send(body: File) {
    this.body = body;
  }
  abort() {
    this.aborted = true;
    this.onabort?.();
  }
  answer(status: number, body: unknown) {
    [this.status, this.responseText] = [status, JSON.stringify(body)];
    return act(async () => this.onload?.());
  }
}

let stored: References;

const show = (ui: React.ReactNode) => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
};
async function showTab(files: Reference[] = [], unusable: References["unusable"] = []) {
  stored = { files, unusable, used_bytes: 0, limits: LIMITS };
  show(<ReferencesTab project={PROJECT} />);
  await screen.findByText(/of 10 KB used/);
}
const png = (name = "a.png", size = 10) => new File(["x".repeat(size)], name, { type: "image/png" });
const drop = (files: File[], on: Element = screen.getByRole("group", { name: "Add files for the project" })) =>
  fireEvent.drop(on, { dataTransfer: { types: ["Files"], files } });
const paste = (on: Element, files: File[], types = ["Files"]) => {
  const event = createEvent.paste(on, { clipboardData: { files, types } });
  fireEvent(on, event);
};

beforeEach(() => {
  FakeXhr.all = [];
  vi.stubGlobal("XMLHttpRequest", FakeXhr);
  vi.spyOn(api, "references").mockImplementation(async () => stored);
});
afterEach(async () => {
  for (const b of screen.queryAllByRole("button", { name: /^(Dismiss|Cancel): / })) await act(async () => b.click());
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it("sends dropped files one after the other, and shows how far each one is", async () => {
  await showTab();
  drop([png("a.png"), png("b.png")]);
  expect(FakeXhr.all.map((x) => x.url)).toEqual(["/api/projects/demo/references?name=a.png"]);
  await act(async () => FakeXhr.all[0]!.upload.onprogress!({ lengthComputable: true, loaded: 4, total: 10 }));
  expect(screen.getByRole<HTMLProgressElement>("progressbar", { name: "Upload of a.png" }).value).toBe(40);
  expect(screen.getByText("40%")).toBeTruthy();
  expect(screen.getByText("Waiting")).toBeTruthy();

  stored = { ...stored, files: [file("a.png")] };
  await FakeXhr.all[0]!.answer(201, file("a.png"));
  expect(screen.getByAltText("a.png")).toBeTruthy();
  expect(FakeXhr.all).toHaveLength(2);
  expect(FakeXhr.all[1]!.body?.name).toBe("b.png");
});

it("shows why an upload failed, and tries again", async () => {
  await showTab();
  drop([png("a.png")]);
  await FakeXhr.all[0]!.answer(415, { detail: "a.png was refused: its content is not png" });
  expect(screen.getByRole("alert").textContent).toContain("Not added. a.png was refused: its content is not png");
  fireEvent.click(screen.getByRole("button", { name: "Try again: a.png" }));
  expect(FakeXhr.all).toHaveLength(2);
  await act(async () => FakeXhr.all[1]!.onerror?.());
  expect(screen.getByRole("alert").textContent).toContain("the connection to Surplus was lost");
  fireEvent.click(screen.getByRole("button", { name: "Dismiss: a.png" }));
  expect(screen.queryByRole("alert")).toBeNull();
});

it("refuses a file that cannot be used without sending it", async () => {
  await showTab();
  drop([png("page.html"), png("big.png", 6000)]);
  expect(screen.getAllByRole("alert").map((a) => a.textContent)).toEqual([
    expect.stringContaining("This type of file cannot be used"),
    expect.stringContaining("the limit for png files is 5 KB"),
  ]);
  expect(screen.queryByRole("button", { name: /^Try again/ })).toBeNull();
  expect(FakeXhr.all).toHaveLength(0);
});

it("cancels an upload and goes on with the next one", async () => {
  await showTab();
  drop([png("a.png"), png("b.png")]);
  await act(async () => screen.getByRole("button", { name: "Cancel: a.png" }).click());
  expect(FakeXhr.all[0]!.aborted).toBe(true);
  expect(screen.queryByText(/a\.png/)).toBeNull();
  expect(FakeXhr.all[1]!.url).toContain("name=b.png");
});

it("takes a pasted screenshot, but not from a field that belongs to something else", async () => {
  await showTab([file("old.png")]);
  const other = document.body.appendChild(document.createElement("textarea"));
  paste(other, [png("image.png")]);
  paste(screen.getByLabelText("Note for old.png"), [png("image.png")], ["text/plain", "Files"]); // text with a picture of it
  expect(FakeXhr.all).toHaveLength(0);
  paste(document.body, [png("image.png")]);
  expect(FakeXhr.all.map((x) => x.url)).toEqual(["/api/projects/demo/references?name=screenshot.png"]);
  other.remove();
});

it("does not let the browser open a file that is dropped next to the box", async () => {
  await showTab();
  const dropped = createEvent.drop(document.body, { dataTransfer: { types: ["Files"], files: [png()] } });
  fireEvent(document.body, dropped);
  expect(dropped.defaultPrevented).toBe(true);
  expect(FakeXhr.all).toHaveLength(0);
});

it("offers the camera next to the file picker", async () => {
  await showTab();
  const camera = screen.getByLabelText<HTMLInputElement>("Take a photo", { selector: "input" });
  expect([camera.getAttribute("capture"), camera.accept]).toEqual(["environment", "image/jpeg,image/png"]);
  const picker = screen.getByLabelText<HTMLInputElement>("Choose files", { selector: "input" });
  expect([picker.multiple, picker.accept.includes("image/*")]).toEqual([true, false]);
  fireEvent.change(camera, { target: { files: [png("image.jpg.png")] } });
  expect(FakeXhr.all).toHaveLength(1);
});

it("shows a picture, plays a video and opens a PDF", async () => {
  await showTab([file("a.png", { note: "The menu" }), file("b.mp4"), file("c.pdf"), file("d.md", { task_id: "T-001" })]);
  const v = "v=2026-12-26T10%3A00%3A00Z";
  expect(screen.getByAltText("The menu").getAttribute("src")).toBe(`/api/projects/demo/references/a.png?${v}`);
  expect(screen.getByLabelText<HTMLVideoElement>("b.mp4", { selector: "video" }).controls).toBe(true);
  expect(screen.getByRole("link", { name: "Open c.pdf" }).getAttribute("target")).toBe("_blank");
  const ofTask = within(screen.getByRole("list", { name: "Files for T-001" }));
  expect(ofTask.getByRole("link", { name: "Open d.md" }).getAttribute("href")).toBe(
    `/api/projects/demo/references/d.md?task_id=T-001&${v}`,
  );
  expect(screen.getByText("T-001 Menu (done)")).toBeTruthy();
});

it("saves a note", async () => {
  const save = vi.spyOn(api, "noteReference").mockImplementation(async (_id, f, note) => {
    stored = { ...stored, files: [file(f.name, { note })] };
    return stored.files[0]!;
  });
  await showTab([file("a.png", { note: "old" })]);
  const note = screen.getByLabelText<HTMLTextAreaElement>("Note for a.png");
  expect(note.value).toBe("old");
  expect(screen.queryByRole("button", { name: "Save note for a.png" })).toBeNull();
  fireEvent.change(note, { target: { value: "Use these colours" } });
  fireEvent.click(screen.getByRole("button", { name: "Save note for a.png" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Save note for a.png" })).toBeNull());
  expect(save).toHaveBeenCalledExactlyOnceWith("demo", expect.objectContaining({ name: "a.png" }), "Use these colours");
  expect(note.value).toBe("Use these colours");
});

it("removes a file only after you confirm, also one that is not usable", async () => {
  const remove = vi.spyOn(api, "deleteReference").mockImplementation(async () => {
    stored = { ...stored, files: [], unusable: [] };
  });
  const ask = vi.fn().mockReturnValueOnce(false).mockReturnValue(true);
  vi.stubGlobal("confirm", ask);
  await showTab([file("a.png")], [{ path: "T-001/x.zip", reason: "files of type .zip are not allowed" }]);
  fireEvent.click(screen.getByRole("button", { name: "Remove a.png" }));
  expect(ask.mock.calls[0]![0]).toContain("a.png");
  expect(remove).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Remove T-001/x.zip" }));
  await waitFor(() => expect(remove).toHaveBeenCalledWith("demo", { task_id: "T-001", name: "x.zip" }));
  await waitFor(() => expect(screen.queryByText(/x\.zip/)).toBeNull());
});

it("the wizard sends its files when the project exists, and a failed one does not lose the project", async () => {
  vi.spyOn(api, "system").mockResolvedValue({
    projects_root: "/p", podman: true, runner_image: true, token: true, detail: "ready", reference_limits: LIMITS,
  });
  const create = vi.spyOn(api, "createProject").mockRejectedValueOnce(new Error("the folder is not empty"));
  create.mockResolvedValue({ id: "demo" } as ProjectDetail);
  const wizard = show(<NewProject />);
  fireEvent.change(screen.getByLabelText("Project name"), { target: { value: "Demo" } });
  for (let i = 0; i < 4; i++) fireEvent.click(screen.getByRole("button", { name: "Next" }));
  await screen.findByText(/up to 5 KB/);
  drop([png("a.png"), png("b.png"), png("c.html")], screen.getByRole("group", { name: "Add reference files" }));
  expect(screen.getByRole("alert").textContent).toContain("c.html: This type of file cannot be used");
  fireEvent.click(screen.getByRole("button", { name: "Leave out b.png" }));
  fireEvent.change(screen.getByLabelText("Note for a.png"), { target: { value: "The logo" } });

  const go = () => act(async () => screen.getByRole("button", { name: "Create project" }).click());
  await go();
  await screen.findByText(/the folder is not empty/);
  expect(FakeXhr.all).toHaveLength(0);
  await go();
  await waitFor(() => expect(location.pathname).toBe("/projects/demo/references"));
  expect(FakeXhr.all.map((x) => x.url)).toEqual(["/api/projects/demo/references?name=a.png&note=The%20logo"]);
  wizard.unmount();
  await FakeXhr.all[0]!.answer(507, { detail: "the disk is full" });
  await showTab();
  expect(screen.getByRole("alert").textContent).toContain("Not added. the disk is full");
  expect(screen.getByRole("button", { name: "Try again: a.png" })).toBeTruthy();
});
