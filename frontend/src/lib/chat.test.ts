import { describe, expect, it } from "vitest";
import { applyEvent, diffLines, emptyAnswer, finishAnswer, parseProposal, restartAnswer, splitNdjson, type ChatMessage } from "./chat";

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

describe("proposals", () => {
  it("recognises the two block types and nothing else", () => {
    expect(parseProposal("language-surplus-goals:chart-maker")).toEqual({ kind: "goals", projectId: "chart-maker" });
    expect(parseProposal("language-surplus-description:surplus")).toEqual({ kind: "description", projectId: "surplus" });
    expect(parseProposal("language-surplus-backlog:x")).toBeNull();
    expect(parseProposal("language-python")).toBeNull();
    expect(parseProposal("language-surplus-goals:../etc")).toBeNull();
    expect(parseProposal(undefined)).toBeNull();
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
