import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import type { Control, InboxQuestion, Review } from "../api/client";
import { NeedsYou } from "./NeedsYou";

const control = (waiting: Control["waiting"], breaker_paused: string[] = []) => ({ waiting, breaker_paused }) as unknown as Control;
const review = (...runs: object[]) => ({ runs, projects: [], ideas: [] }) as unknown as Review;
const ask = (project_name: string) => ({ project_name }) as InboxQuestion;
const links = () => screen.queryAllByRole("link").map((a) => [a.textContent, a.getAttribute("href")]);
afterEach(cleanup);

it("lists questions and runs, with a warning for failing tests, also while agents can go on", () => {
  render(
    <NeedsYou
      questions={[ask("Bird log"), ask("Recipe box")]}
      review={review({ id: 1, tests: "pass" }, { id: 2, tests: "fail" }, { id: 3, tests: "pass", merging: true })}
      control={control(null)}
    />,
  );
  expect(screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent)).toEqual(["2 questions from agents", "2 finished runs to look at"]);
  expect(screen.getByText(/Bird log and Recipe box/)).toBeTruthy();
  expect(screen.getByText(/In 1 of them the tests fail/)).toBeTruthy();
  expect(screen.queryByText(/Agents are idle/)).toBeNull();
  expect(links()).toEqual([["Answer", "/inbox"], ["Review", "/review"]]);
});

it("opens a single run directly, links to every project with proposals, and says when agents stand still", () => {
  const waiting = { review: 1, answer: 0, proposed: 5, review_runs: [7], proposed_projects: ["demo", "other"] };
  render(<NeedsYou questions={[]} review={review({ id: 7, tests: "pass", project_name: "Demo" })} control={control(waiting, ["demo"])} />);
  expect(screen.getByText(/Agents are idle/)).toBeTruthy();
  expect(links()).toEqual([
    ["Open projects", "/projects"],
    ["Review", "/review/7"],
    ["Decide in demo", "/projects/demo/backlog/proposals"],
    ["Decide in other", "/projects/other/backlog/proposals"],
  ]);
});
