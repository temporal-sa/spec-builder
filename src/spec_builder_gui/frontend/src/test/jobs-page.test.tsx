import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

import { JobsPage } from "../pages/jobs-page";

function jsonResponse(payload: unknown) {
  return {
    ok: true,
    status: 200,
    json: async () => payload,
  } as Response;
}

describe("JobsPage", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn());
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  test("should show only final jobs on the past specs page", async () => {
    vi.mocked(fetch).mockResolvedValue(
      jsonResponse({
        items: [
          {
            jobId: "job-running",
            workflowId: "workflow-running",
            projectName: "Live Draft",
            status: "running",
            currentPhase: "draft",
            iteration: 0,
            createdAt: "2026-04-02T10:00:00Z",
            updatedAt: "2026-04-02T10:01:00Z",
          },
          {
            jobId: "job-complete",
            workflowId: "workflow-complete",
            projectName: "Released Spec",
            status: "completed",
            currentPhase: "completed",
            iteration: 1,
            createdAt: "2026-04-01T10:00:00Z",
            updatedAt: "2026-04-01T10:10:00Z",
          },
        ],
        total: 2,
      }),
    );

    render(
      <MemoryRouter
        future={{
          v7_relativeSplatPath: true,
          v7_startTransition: true,
        }}
      >
        <JobsPage finalOnly />
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByText("Released Spec")).toBeInTheDocument();
    });

    expect(screen.queryByText("Live Draft")).not.toBeInTheDocument();
  });

  test("should treat needs review as a final job status", async () => {
    vi.mocked(fetch).mockResolvedValue(
      jsonResponse({
        items: [
          {
            jobId: "job-review",
            workflowId: "workflow-review",
            projectName: "Needs Review",
            status: "needs_review",
            currentPhase: "completed",
            iteration: 1,
            createdAt: "2026-04-01T10:00:00Z",
            updatedAt: "2026-04-01T10:10:00Z",
          },
        ],
        total: 1,
      }),
    );

    render(
      <MemoryRouter
        future={{
          v7_relativeSplatPath: true,
          v7_startTransition: true,
        }}
      >
        <JobsPage finalOnly />
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByText("Needs Review")).toBeInTheDocument();
      expect(screen.getAllByText(/needs review/i).length).toBeGreaterThan(0);
    });
  });

  test("should issue a filtered job request after search input changes", async () => {
    const fetchMock = vi.mocked(fetch);
    fetchMock.mockResolvedValue(
      jsonResponse({
        items: [],
        total: 0,
      }),
    );

    const user = userEvent.setup();
    render(
      <MemoryRouter
        future={{
          v7_relativeSplatPath: true,
          v7_startTransition: true,
        }}
      >
        <JobsPage />
      </MemoryRouter>,
    );

    await user.type(screen.getByLabelText(/search/i), "playlist");

    await waitFor(() => {
      expect(
        fetchMock.mock.calls.some(([url]) => String(url).includes("search=playlist")),
      ).toBe(true);
    });
  });

  test("should retry job polling after a transient refresh failure", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.mocked(fetch);
    fetchMock
      .mockRejectedValueOnce(new Error("Temporary list failure"))
      .mockResolvedValueOnce(
        jsonResponse({
          items: [
            {
              jobId: "job-recovered",
              workflowId: "workflow-recovered",
              projectName: "Recovered Draft",
              status: "running",
              currentPhase: "draft",
              iteration: 0,
              createdAt: "2026-04-02T10:00:00Z",
              updatedAt: "2026-04-02T10:01:00Z",
            },
          ],
          total: 1,
        }),
      );

    render(
      <MemoryRouter
        future={{
          v7_relativeSplatPath: true,
          v7_startTransition: true,
        }}
      >
        <JobsPage />
      </MemoryRouter>,
    );

    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByText("Temporary list failure")).toBeInTheDocument();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });

    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByText("Recovered Draft")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});
