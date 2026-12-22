import { describe, expect, it } from "vitest";
import { brief, byProject, nextId } from "./review";
import { joinSpeech, speechProblem } from "./speech";

describe("review", () => {
  it("shortens a report at a sentence end", () => {
    const text = `Added the module src/duplicates.*, which finds songs twice. ${"It also does more. ".repeat(20)}`;
    expect(brief(text, 90)).toBe("Added the module src/duplicates.*, which finds songs twice. It also does more.");
    expect(brief("Short.")).toBe("Short.");
    expect(brief("word ".repeat(100), 50)).toMatch(/word…$/);
  });

  it("goes project by project and to a neighbour after each run", () => {
    const runs = [{ project_id: "b", id: 3 }, { project_id: "a", id: 2 }, { project_id: "b", id: 1 }];
    expect(byProject(runs, [{ id: "a" }, { id: "b" }]).map((r) => r.id)).toEqual([2, 3, 1]);
    expect(nextId([2, 3, 1], 3)).toBe(1);
    expect(nextId([2, 3, 1], 1)).toBe(3);
    expect(nextId([2], 2)).toBeNull();
  });

  it("adds spoken words to typed ones", () => {
    expect(joinSpeech("", " make it blue ")).toBe("make it blue");
    expect(joinSpeech("Please", "make it blue")).toBe("Please make it blue");
    expect(joinSpeech("Please\n", "go")).toBe("Please\ngo");
    expect(joinSpeech("Please", "")).toBe("Please");
    expect(speechProblem("service-not-allowed")).toMatch(/keyboard/);
    expect(speechProblem("aborted")).toBeNull();
  });
});
