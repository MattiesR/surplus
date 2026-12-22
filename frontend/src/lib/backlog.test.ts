import { describe, expect, it } from "vitest";
import type { Task } from "../api/client";
import { mergeOrder, split, toView, viewOf } from "./backlog";

const task = (id: string, done = false, flags: string[] = []): Task => ({
  id,
  title: id,
  priority: 2,
  size: null,
  done,
  acceptance: null,
  flags,
  notes: [],
});
const ids = (tasks: Task[]) => tasks.map((t) => t.id);

describe("split", () => {
  it("puts every task in exactly one list", () => {
    const tasks = [
      task("T-009", true),
      task("T-004", false, ["proposed"]),
      task("T-002"),
      task("T-010", true, ["proposed"]),
      task("T-001", false, ["blocked"]),
      task("T-1000", true),
      task("T-003", false, ["proposed", "blocked"]),
    ];
    const s = split(tasks);
    expect(ids(s.todo)).toEqual(["T-002", "T-001"]); // file order; blocked tasks still wait to run
    expect(ids(s.proposals)).toEqual(["T-004", "T-003"]);
    expect(ids(s.done)).toEqual(["T-1000", "T-010", "T-009"]); // newest task first
    expect(s.todo.length + s.proposals.length + s.done.length).toBe(tasks.length);
  });

  it("returns a reopened proposal to the proposals", () => {
    expect(viewOf(task("T-001", true, ["proposed"]))).toBe("done");
    expect(viewOf(task("T-001", false, ["proposed"]))).toBe("proposals");
  });
});

describe("mergeOrder", () => {
  it("moves only the shown tasks and keeps every id", () => {
    expect(mergeOrder(["a", "X", "b", "Y", "c"], ["c", "a", "b"])).toEqual(["c", "X", "a", "Y", "b"]);
    expect(mergeOrder(["a", "X"], ["a"])).toEqual(["a", "X"]);
  });
});

describe("toView", () => {
  it("falls back to the tasks waiting to run", () => {
    expect(toView("done")).toBe("done");
    expect(toView(undefined)).toBe("todo");
    expect(toView("nope")).toBe("todo");
  });
});
