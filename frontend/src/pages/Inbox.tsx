import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, type InboxQuestion } from "../api/client";
import { MediaList } from "../components/Media";
import { since } from "../lib/format";
import { splitMedia } from "../lib/media";
import { Link } from "../lib/router";

const key = (q: InboxQuestion) => `${q.project_id}/${q.run_id}/${q.question_id}`;

export function QuestionCard({ q, compact = false }: { q: InboxQuestion; compact?: boolean }) {
  const qc = useQueryClient();
  const [text, setText] = useState("");
  const answer = useMutation({
    mutationFn: (value: string | null) =>
      api.answer({ project_id: q.project_id, run_id: q.run_id, question_id: q.question_id, answer: value }),
    onSuccess: (data) => {
      qc.setQueryData(["inbox"], data);
      void qc.invalidateQueries({ queryKey: ["project", q.project_id] });
    },
  });
  const id = `q-${key(q).replace(/[^a-zA-Z0-9]/g, "-")}`;
  const { general, perOption } = splitMedia(q.media ?? [], q.options);
  const compare = perOption.some((files) => files.length > 0);
  const choose = (o: string) => {
    const recommended = Boolean(q.recommended && o.startsWith(q.recommended));
    return (
      <button
        key={o}
        type="button"
        className="option"
        data-recommended={recommended || undefined}
        disabled={answer.isPending}
        onClick={() => answer.mutate(o)}
      >
        {o}
        {recommended && <small>The agent recommends this</small>}
      </button>
    );
  };
  return (
    <li className="card list-none space-y-3 p-5 sm:p-8" aria-labelledby={id}>
      {!compact && <div className="text-sm muted">
        {q.project_name} · {q.task_id ? `${q.task_id} ${q.task_title ?? ""}` : "no task"} ·{" "}
        <Link href={`/runs/${q.run_id}`}>run r{q.run_id}</Link> · {since(q.asked_at)}
      </div>}
      <p id={id} className={`font-medium ${compact ? "" : "text-xl leading-snug"}`}>
        {q.question_id}. {q.text}
      </p>
      <MediaList run={q.run_id} items={general} />
      {q.options.length > 0 && (
        <div className={compare ? "media-grid" : "space-y-2.5"} role="group" aria-label={`Options for ${q.question_id}`}>
          {compare
            ? q.options.map((o, i) => (
                <div key={o} className="media-option">
                  <MediaList run={q.run_id} items={perOption[i]!} />
                  {choose(o)}
                </div>
              ))
            : q.options.map(choose)}
        </div>
      )}
      <form
        className="flex flex-wrap items-center gap-2 pt-1"
        onSubmit={(e) => {
          e.preventDefault();
          if (text.trim()) answer.mutate(text.trim());
        }}
      >
        <label className="sr-only" htmlFor={`${id}-text`}>
          Your answer
        </label>
        <input
          id={`${id}-text`}
          className="field min-w-0 flex-[1_1_14rem]"
          placeholder={q.options.length > 0 ? "Or write your own answer" : "Your answer"}
          value={text}
          maxLength={2000}
          onChange={(e) => setText(e.target.value)}
        />
        <button className="btn btn-primary" type="submit" disabled={answer.isPending || !text.trim()}>
          Answer
        </button>
        <button className="btn" type="button" disabled={answer.isPending} onClick={() => answer.mutate(null)}>
          Skip
        </button>
      </form>
      {answer.error && (
        <p className="text-sm" role="alert">
          <span aria-hidden>▲</span> {answer.error.message}
        </p>
      )}
    </li>
  );
}

/** Questions agents asked, across all projects, one at a time. Answers go into each project's decisions.md. */
export function InboxPage() {
  const inbox = useQuery({ queryKey: ["inbox"], queryFn: api.inbox, refetchInterval: 60_000 });
  const [chosen, setChosen] = useState<string | null>(null);
  const questions = inbox.data ?? [];
  const shown = questions.find((q) => key(q) === chosen) ?? questions[0];
  const others = questions.filter((q) => q !== shown);
  return (
    <div className="calm">
      <h1 className="calm-h1">Inbox</h1>
      <p className="mt-1 muted">
        Questions agents asked. The next run of the task gets your answer, and it is kept in the project's decisions.md. Skip a
        question, and the agent decides.
      </p>
      {inbox.error && (
        <p className="card mt-6 p-3 text-sm" role="alert">
          <span aria-hidden>▲</span> {inbox.error.message}
        </p>
      )}
      {inbox.data && !shown && <p className="card mt-6 p-5 muted">No open questions.</p>}
      {shown && (
        <ul className="mt-6">
          <QuestionCard key={key(shown)} q={shown} />
        </ul>
      )}
      {others.length > 0 && (
        <>
          <h2 className="calm-h2">After this</h2>
          <ul className="rows">
            {others.map((q) => (
              <li key={key(q)}>
                <div>
                  <h3>{q.text}</h3>
                  <p>
                    {q.project_name}, {since(q.asked_at)}
                  </p>
                </div>
                <button
                  type="button"
                  className="btn btn-big"
                  aria-label={`Show: ${q.text}`}
                  onClick={() => {
                    setChosen(key(q));
                    window.scrollTo(0, 0);
                  }}
                >
                  Show
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
