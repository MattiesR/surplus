import { describe, expect, it } from "vitest";
import { applyEvent, diffLines, earlierMessages, emptyAnswer, finishAnswer, linkKind, parseProposal, parseTasks, restartAnswer, sameTask, splitNdjson, type ChatMessage } from "./chat";

describe("chat events", () => {
  it("builds the answer from events and leaves the question alone", () => {
    let msgs: ChatMessage[] = [{ role: "user", text: "q" }, emptyAnswer()];
    msgs = applyEvent(msgs, { type: "session", session_id: "s", model: "claude-sonnet-5-5" });
    msgs = applyEvent(msgs, { type: "tool", text: "Read: README.md", is_error: false });
    msgs = applyEvent(msgs, { type: "text", text: "Hel" });
    msgs = applyEvent(msgs, { type: "text", text: "lo" });
    msgs = applyEvent(msgs, { type: "done", session_id: "s", is_error: false, subtype: "success", turns: 2 });
    expect(msgs[0]).toEqual({ role: "user", text: "q" });
    expect(msgs[1]).toMatchObject({ text: "Hello", done: true, error: null, model: "claude-sonnet-5-5" });
    expect((msgs[1] as { tools: unknown[] }).tools).toEqual([{ text: "Read: README.md", isError: false }]);
  });

  it("errors finish the answer; stopping keeps what arrived", () => {
    const err = applyEvent([emptyAnswer()], { type: "error", message: "boom" });
    expect(err[0]).toMatchObject({ done: true, error: "boom" });
    const partial = applyEvent([emptyAnswer()], { type: "text", text: "half" });
    expect(finishAnswer(partial, "Stopped.")[0]).toMatchObject({ text: "half", done: true, error: "Stopped." });
    expect(finishAnswer(err, "Stopped.")).toBe(err);
  });

  it("replays an answer from the start after a lost connection", () => {
    const partial = applyEvent([{ role: "user", text: "q" }, emptyAnswer()], { type: "text", text: "half" });
    expect(applyEvent(restartAnswer(partial), { type: "text", text: "half and more" })).toMatchObject([
      { text: "q" },
      { text: "half and more", done: false },
    ]);
    expect(restartAnswer([])).toEqual([]);
  });

  it("keeps a notice with the answer it is about", () => {
    const m = applyEvent([emptyAnswer()], { type: "notice", text: "New session." });
    expect(applyEvent(m, { type: "text", text: "Hi" })[0]).toMatchObject({ notice: "New session.", text: "Hi", done: false });
    expect(restartAnswer(m)).toEqual([emptyAnswer()]); // the replay brings it again
  });

  it("gives the earlier messages without failed answers and tools", () => {
    const failed = applyEvent([emptyAnswer()], { type: "error", message: "boom" });
    const answered = applyEvent([emptyAnswer()], { type: "text", text: "A" });
    expect(earlierMessages([{ role: "user", text: "q" }, ...failed, { role: "user", text: "q2" }, ...answered])).toEqual([
      { role: "user", text: "q" },
      { role: "user", text: "q2" },
      { role: "assistant", text: "A" },
    ]);
  });

  it("explains running out of turns", () => {
    const m = applyEvent([emptyAnswer()], { type: "done", session_id: null, is_error: true, subtype: "error_max_turns", turns: 30 });
    expect(m[0]).toMatchObject({ done: true });
    expect((m[0] as { error: string }).error).toMatch(/ran out of turns/);
  });

  it("splits NDJSON across chunk boundaries", () => {
    const a = splitNdjson('{"type":"text","text":"a"}\n{"type":"te');
    expect(a.events).toEqual([{ type: "text", text: "a" }]);
    const b = splitNdjson(a.rest + 'xt","text":"b"}\nnot json\n');
    expect(b.events).toEqual([{ type: "text", text: "b" }]);
    expect(b.rest).toBe("");
  });
});

describe("links in an answer", () => {
  it("tells pages of the app from websites and anything else", () => {
    expect(linkKind("/runs/12")).toBe("app");
    expect(linkKind("https://example.com")).toBe("web");
    for (const href of ["//evil.example", "/\\evil.example", "backend/a.py:3", "javascript:alert(1)", "", undefined])
      expect(linkKind(href)).toBeNull();
  });
});

describe("proposals", () => {
  it("recognises the three block types and nothing else", () => {
    expect(parseProposal("language-surplus-goals:chart-maker")).toEqual({ kind: "goals", projectId: "chart-maker" });
    expect(parseProposal("language-surplus-description:surplus")).toEqual({ kind: "description", projectId: "surplus" });
    expect(parseProposal("language-surplus-tasks:surplus")).toEqual({ kind: "tasks", projectId: "surplus" });
    expect(parseProposal("language-surplus-backlog:x")).toBeNull();
    expect(parseProposal("language-python")).toBeNull();
    expect(parseProposal("language-surplus-goals:../etc")).toBeNull();
    expect(parseProposal(undefined)).toBeNull();
  });

  it("reads drafted tasks", () => {
    const { tasks, unread } = parseTasks(
      "- (P1, ~S) Add CSV export — acceptance: exports every row\n  with a header\n\n" +
        "- [ ] T-007 (P3) Dark  mode\n- Fix (P1) typo in README\n",
    );
    expect(tasks).toEqual([
      { title: "Add CSV export", priority: 1, size: "S", acceptance: "exports every row with a header" },
      { title: "Dark mode", priority: 3, size: null, acceptance: null },
      { title: "Fix (P1) typo in README", priority: 2, size: null, acceptance: null },
    ]);
    expect(unread).toEqual([]);
  });

  it("reports lines that are not a new task instead of guessing", () => {
    const bad = ["Some prose", "- (P7) Bad priority", "- (P1, ~XL) Bad size", "- [x] (P1) Finished", "- A — acceptance: b — acceptance: c"];
    expect(parseTasks(bad.join("\n"))).toEqual({ tasks: [], unread: expect.arrayContaining(bad) });
    expect(parseTasks("- (P1, ~S) \n").tasks).toEqual([]);
    expect(parseTasks("")).toEqual({ tasks: [], unread: [] });
  });

  it("finds a drafted task that is already in the backlog", () => {
    const draft = parseTasks("- (P1) Add CSV export").tasks[0]!;
    const backlog = [{ id: "T-001", title: "Other" }, { id: "T-002", title: "add CSV  Export" }];
    expect(sameTask(draft, backlog)?.id).toBe("T-002");
    expect(sameTask(draft, [])).toBeUndefined();
  });

  it("diffs lines", () => {
    expect(diffLines("a\nb\nc\n", "a\nB\nc\nd\n")).toEqual([
      { op: " ", text: "a" },
      { op: "-", text: "b" },
      { op: "+", text: "B" },
      { op: " ", text: "c" },
      { op: "+", text: "d" },
    ]);
    expect(diffLines("same\n", "same")).toEqual([{ op: " ", text: "same" }]);
  });
});
