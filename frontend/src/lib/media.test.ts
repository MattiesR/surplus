import { expect, it } from "vitest";
import { mediaKind, mediaUrl, splitMedia } from "./media";

it("knows how to show each type the server keeps", () => {
  const kinds = ["a.png", "a.jpg", "a.jpeg", "a.webp", "a.gif", "a.svg", "a.mp4", "a.webm", "a.html", "a.pdf"].map(mediaKind);
  expect(kinds).toEqual([...Array<string>(6).fill("image"), "video", "video", "page", "document"]);
});

it("keeps a file name inside its own run", () => {
  expect(mediaUrl(7, "../../x?.png")).toBe("/api/runs/7/media/..%2F..%2Fx%3F.png");
});

it("puts files with their option, and an unknown option's file with the question", () => {
  const m = (file: string, option: string | null) => ({ file, caption: "", option });
  const [all, a, b, odd] = [m("all.png", null), m("a.png", "A top"), m("b.png", "B side"), m("odd.png", "C gone")];
  expect(splitMedia([b, all, a, odd], ["A top", "B side", "D none"])).toEqual({ general: [all, odd], perOption: [[a], [b], []] });
});
