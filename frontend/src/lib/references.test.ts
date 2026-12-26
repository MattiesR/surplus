import { describe, expect, it } from "vitest";
import { accepted, check, fileSize, fromPath, pasted } from "./references";

const MB = 1024 * 1024;
const LIMITS = { project_bytes: 10 * MB, file_bytes: { ".png": 5 * MB, ".jpg": 5 * MB, ".jpeg": 5 * MB, ".mp4": 8 * MB, ".md": MB } };
const file = (name: string, size = 10): File => {
  const f = new File(["x"], name);
  Object.defineProperty(f, "size", { value: size });
  return f;
};
const problems = (files: File[], used = 0) => check(files, LIMITS, used).map((c) => c.problem);

describe("check", () => {
  it("accepts allowed files, whatever the case of the name", () => {
    expect(problems([file("a.png"), file("B.JPG"), file("notes.md")])).toEqual([null, null, null]);
  });

  it("says why a file cannot be used", () => {
    const [html, folder, heic, empty, large] = problems([
      file("a.html"), file("a folder"), file("IMG_1.HEIC"), file("a.png", 0), file("a.png", 6 * MB),
    ]);
    expect(html).toBe("This type of file cannot be used. Possible are png, jpg, mp4, md.");
    expect(folder).toBe(html);
    expect(heic).toContain("JPEG");
    expect(empty).toBe("The file is empty.");
    expect(large).toBe("It is 6.0 MB; the limit for png files is 5.0 MB.");
  });

  it("counts the files of the project and those chosen together", () => {
    const [first, second, third] = problems([file("a.png", 4 * MB), file("b.png", 4 * MB), file("c.png", 3 * MB)], 3 * MB);
    expect([first, third]).toEqual([null, null]); // the second one does not take room
    expect(second).toContain("larger than 10 MB together");
  });

  it("leaves it to the server while the limits are not known", () => {
    expect(check([file("a.html")], undefined, 0)[0]!.problem).toBeNull();
  });
});

it("asks for exact types, so that a phone converts its photos", () => {
  expect(accepted(LIMITS)).toBe(".png,image/png,.jpg,image/jpeg,.jpeg,image/jpeg,.mp4,video/mp4,.md");
});

it("names a pasted picture, and keeps the name of a copied file", () => {
  expect(pasted([new File(["x"], "image.png", { type: "image/png" }), file("plan.pdf")]).map((f) => [f.name, f.type])).toEqual([
    ["screenshot.png", "image/png"],
    ["plan.pdf", ""],
  ]);
});

it("reads the path of an unusable file", () => {
  expect(fromPath("T-012/a.zip")).toEqual({ task_id: "T-012", name: "a.zip" });
  expect(fromPath("a.zip")).toEqual({ task_id: null, name: "a.zip" });
});

it("writes sizes for people", () => {
  expect([10, 2048, 1.5 * MB, 200 * MB, 1024 * MB].map(fileSize)).toEqual(["10 B", "2 KB", "1.5 MB", "200 MB", "1.0 GB"]);
});
