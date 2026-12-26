import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api, type ProjectDetail } from "../api/client";
import { Order } from "./Order";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const project = { id: "demo", backlog: ["T-001", "T-002", "T-003"].map((id) => ({ id, title: `Title ${id}` })) } as unknown as ProjectDetail;

it("stores only the links that stay ticked, after one click", async () => {
  vi.spyOn(api, "suggestOrder").mockResolvedValue({
    links: [
      { task: "T-002", after: "T-001", why: "It uses the parser." },
      { task: "T-003", after: "T-001", why: "" },
    ],
    duplicates: [{ task: "T-003", same_as: "T-002", why: "Both export." }],
  });
  const add = vi.spyOn(api, "addLinks").mockResolvedValue({ hash: "h" });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <Order project={project} />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Suggest the order" }));
  await screen.findByRole("region", { name: "Suggested order" });
  expect(document.body.textContent).toContain("It uses the parser.");
  expect(document.body.textContent).toContain("Probably the same task twice");
  expect(add).not.toHaveBeenCalled();
  fireEvent.click(screen.getAllByRole("checkbox")[1]!);
  fireEvent.click(screen.getByRole("button", { name: "Use this link" }));
  await waitFor(() => expect(add).toHaveBeenCalledExactlyOnceWith("demo", [{ task: "T-002", after: "T-001" }]));
  await screen.findByText("Saved: agents now follow this order.");
});
