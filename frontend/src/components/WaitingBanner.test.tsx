import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { type Waiting, waitingItems } from "../lib/waiting";
import { WaitingBanner } from "./WaitingBanner";

const none: Waiting = { review: 0, answer: 0, proposed: 0, review_runs: [], proposed_projects: [] };
const links = () => screen.getAllByRole("link").map((a) => [a.textContent, a.getAttribute("href")]);

afterEach(cleanup);

describe("WaitingBanner", () => {
  it("is absent unless the agents wait on you", () => {
    const { container, rerender } = render(<WaitingBanner waiting={null} />);
    expect(container.innerHTML).toBe("");
    rerender(<WaitingBanner waiting={none} />);
    expect(container.innerHTML).toBe("");
  });

  it("shows each count with a link to where you act on it", () => {
    render(
      <WaitingBanner
        waiting={{ review: 2, answer: 1, proposed: 3, review_runs: [4, 7], proposed_projects: ["demo"] }}
      />,
    );
    expect(screen.getByRole("region", { name: /Agents are idle: they wait on you/ })).toBeTruthy();
    expect(screen.getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "2 runs to reviewReview",
      "1 task with an open questionAnswer",
      "3 proposed tasksDecide",
    ]);
    expect(links()).toEqual([
      ["Review", "/review"],
      ["Answer", "/inbox"],
      ["Decide", "/projects/demo/backlog/proposals"],
    ]);
  });

  it("leaves out what does not hold the agents back", () => {
    render(<WaitingBanner waiting={{ ...none, answer: 2 }} />);
    expect(screen.getByRole("listitem").textContent).toBe("2 tasks with open questionsAnswer");
    expect(links()).toEqual([["Answer", "/inbox"]]);
  });
});

describe("waitingItems", () => {
  it("opens a single run directly, and counts runs rather than tasks", () => {
    expect(waitingItems({ ...none, review: 1, review_runs: [7] })[0]).toEqual({
      key: "review",
      text: "1 run to review",
      links: [{ href: "/review/7", label: "Review" }],
    });
    expect(waitingItems({ ...none, review: 1, review_runs: [7, 9] })[0]?.text).toBe("2 runs to review");
  });

  it("links to every project with proposals", () => {
    const [item] = waitingItems({ ...none, proposed: 5, proposed_projects: ["demo", "other"] });
    expect(item?.links).toEqual([
      { href: "/projects/demo/backlog/proposals", label: "Decide in demo" },
      { href: "/projects/other/backlog/proposals", label: "Decide in other" },
    ]);
  });
});
