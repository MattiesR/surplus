import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api, type InboxQuestion, type Media } from "../api/client";
import { QuestionCard } from "../pages/Inbox";
import { MediaList } from "./Media";

const show = (ui: React.ReactNode) => render(<QueryClientProvider client={new QueryClient()}>{ui}</QueryClientProvider>);
const file = (name: string, caption = "", option: string | null = null): Media => ({ file: name, caption, option });
const question = (over: Partial<InboxQuestion> = {}): InboxQuestion => ({
  project_id: "demo", project_name: "Demo", run_id: 7, task_id: "T-1", task_title: "Menu", question_id: "Q1", text: "Which menu?",
  options: ["A top", "B side"], recommended: "B", asked_at: new Date().toISOString(), media: [], ...over,
});

beforeEach(() => {
  // jsdom has no modal dialogs.
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function () {
    this.open = false;
    this.dispatchEvent(new Event("close"));
  };
  vi.spyOn(api, "mediaExists").mockResolvedValue(true);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("shows an image with its caption as alt text, and opens it full screen", () => {
  show(<MediaList run={7} items={[file("a.png", "The menu at the top")]} />);
  const img = screen.getByAltText("The menu at the top");
  expect(img.getAttribute("src")).toBe("/api/runs/7/media/a.png");
  fireEvent.click(img);
  const dialog = screen.getByRole("dialog", { name: "The menu at the top" });
  expect(within(dialog).getByAltText("The menu at the top")).toBeTruthy();
  fireEvent.click(within(dialog).getByRole("button", { name: "Close" }));
  expect(screen.queryByRole("dialog")).toBeNull();
});

it("uses the file name when there is no caption", () => {
  show(<MediaList run={7} items={[file("a.png")]} />);
  expect(screen.getByAltText("a.png")).toBeTruthy();
});

it("gives a video controls and never starts it by itself", () => {
  show(<MediaList run={7} items={[file("a.mp4", "The animation")]} />);
  const video = screen.getByLabelText<HTMLVideoElement>("The animation");
  expect([video.tagName, video.controls, video.autoplay]).toEqual(["VIDEO", true, false]);
});

it("runs HTML only in a sandbox without the dashboard's origin, also full screen", async () => {
  show(<MediaList run={7} items={[file("deck.html", "The options")]} />);
  expect((await screen.findByTitle("The options")).getAttribute("sandbox")).toBe("allow-scripts");
  fireEvent.click(screen.getByRole("button", { name: "Full screen: The options" }));
  const frames = screen.getAllByTitle("The options");
  expect(frames.map((f) => f.getAttribute("sandbox"))).toEqual(["allow-scripts", "allow-scripts"]);
  expect(screen.getByRole("dialog").contains(frames[1]!)).toBe(true);
});

it("links to a PDF in a new tab", async () => {
  show(<MediaList run={7} items={[file("a.pdf", "The slides")]} />);
  const link = await screen.findByRole("link", { name: "Open PDF: The slides" });
  expect([link.getAttribute("href"), link.getAttribute("target")]).toEqual(["/api/runs/7/media/a.pdf", "_blank"]);
});

it("says so when a file is missing, whatever its type", async () => {
  vi.mocked(api.mediaExists).mockImplementation((url) => (url.endsWith("html") ? Promise.resolve(false) : Promise.reject(new Error("offline"))));
  const { container } = show(<MediaList run={7} items={[file("a.png", "one"), file("b.mp4", "two"), file("c.html", "three"), file("d.pdf", "four")]} />);
  fireEvent.error(screen.getByAltText("one"));
  fireEvent.error(screen.getByLabelText("two"));
  await waitFor(() => expect(screen.getAllByText(/is missing or cannot be shown/)).toHaveLength(4));
  expect(container.querySelector("img, video, iframe, a")).toBeNull();
  expect(screen.getByText("three")).toBeTruthy(); // what it was
});

it("shows each option's files with that option, and answers from there", async () => {
  const answer = vi.spyOn(api, "answer").mockResolvedValue([]);
  show(<QuestionCard q={question({ media: [file("b.png", "At the side", "B side"), file("a.png", "At the top", "A top"), file("now.png", "Now")] })} />);
  const options = screen.getByRole("group", { name: "Options for Q1" });
  expect(options.contains(screen.getByAltText("Now"))).toBe(false);
  const [a, b] = [...options.children] as [HTMLElement, HTMLElement];
  expect(within(a).getByAltText("At the top")).toBeTruthy();
  expect(within(b).getByAltText("At the side")).toBeTruthy();
  expect(within(a).getByRole("button", { name: "A top" })).toBeTruthy();
  fireEvent.click(within(b).getByRole("button", { name: "B side (recommended)" }));
  await waitFor(() =>
    expect(answer).toHaveBeenCalledExactlyOnceWith({ project_id: "demo", run_id: 7, question_id: "Q1", answer: "B side" }),
  );
});

it("does not change a question without files", () => {
  const { container } = show(<QuestionCard q={question()} />);
  const options = screen.getByRole("group", { name: "Options for Q1" });
  expect(options.className).toBe("flex flex-wrap gap-2");
  expect([...options.children].map((c) => `${c.tagName} ${c.textContent}`)).toEqual(["BUTTON A top", "BUTTON B side (recommended)"]);
  expect(container.querySelector("[class*=media]")).toBeNull();
});
