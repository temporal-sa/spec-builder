import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

import { NewJobPage } from "../pages/new-job-page";

function jsonResponse(payload: unknown, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => payload,
  } as Response;
}

describe("NewJobPage", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn());
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  test("should validate required fields before job submission", async () => {
    const user = userEvent.setup();
    render(
      <MemoryRouter
        initialEntries={["/"]}
        future={{
          v7_relativeSplatPath: true,
          v7_startTransition: true,
        }}
      >
        <Routes>
          <Route path="/" element={<NewJobPage />} />
        </Routes>
      </MemoryRouter>,
    );

    await user.click(screen.getByRole("button", { name: /launch spec workflow/i }));

    expect(screen.getByText(/project name is required/i)).toBeInTheDocument();
  });

  test("should upload files in multiple rounds and allow removing one before submit", async () => {
    const fetchMock = vi.mocked(fetch);
    fetchMock.mockResolvedValueOnce(
      jsonResponse({
        artifactId: "artifact-1",
        filename: "brief.pdf",
        mimeType: "application/pdf",
        sizeBytes: 1000,
        kind: "pdf",
      }),
    );
    fetchMock.mockResolvedValueOnce(
      jsonResponse({
        artifactId: "artifact-2",
        filename: "diagram.png",
        mimeType: "image/png",
        sizeBytes: 2000,
        kind: "image",
      }),
    );

    const user = userEvent.setup();
    render(
      <MemoryRouter
        initialEntries={["/"]}
        future={{
          v7_relativeSplatPath: true,
          v7_startTransition: true,
        }}
      >
        <Routes>
          <Route path="/" element={<NewJobPage />} />
        </Routes>
      </MemoryRouter>,
    );

    const fileInput = screen.getByLabelText(/artifacts/i);
    await user.upload(fileInput, new File(["pdf"], "brief.pdf", { type: "application/pdf" }));
    await user.upload(fileInput, new File(["png"], "diagram.png", { type: "image/png" }));

    await waitFor(() => {
      expect(screen.getByText("brief.pdf")).toBeInTheDocument();
      expect(screen.getByText("diagram.png")).toBeInTheDocument();
    });

    const removeButtons = screen.getAllByRole("button", { name: /remove/i });
    await user.click(removeButtons[0]);

    expect(screen.queryByText("brief.pdf")).not.toBeInTheDocument();
    expect(screen.getByText("diagram.png")).toBeInTheDocument();
  });

  test("should include implementation settings when the launch option is enabled", async () => {
    const fetchMock = vi.mocked(fetch);
    fetchMock
      .mockResolvedValueOnce(
        jsonResponse({
          artifactId: "artifact-1",
          filename: "brief.pdf",
          mimeType: "application/pdf",
          sizeBytes: 1000,
          kind: "pdf",
        }),
      )
      .mockResolvedValueOnce(
        jsonResponse({
          jobId: "job-1",
          workflowId: "workflow-1",
          status: "queued",
          createdAt: "2026-04-08T10:00:00Z",
        }),
      );

    const user = userEvent.setup();
    render(
      <MemoryRouter
        initialEntries={["/"]}
        future={{
          v7_relativeSplatPath: true,
          v7_startTransition: true,
        }}
      >
        <Routes>
          <Route path="/" element={<NewJobPage />} />
          <Route path="/jobs/:jobId" element={<div>detail</div>} />
        </Routes>
      </MemoryRouter>,
    );

    await user.type(screen.getByLabelText(/project name/i), "Implementation Job");
    await user.type(screen.getByLabelText(/output directory/i), "/tmp/out");
    await user.upload(
      screen.getByLabelText(/artifacts/i),
      new File(["pdf"], "brief.pdf", { type: "application/pdf" }),
    );
    await waitFor(() => {
      expect(screen.getByText("brief.pdf")).toBeInTheDocument();
    });

    await user.click(
      screen.getByRole("checkbox", { name: /launch implementation after the approved spec is frozen/i }),
    );
    await user.type(screen.getByLabelText(/repo owner/i), "acme");
    await user.type(screen.getByLabelText(/repo name/i), "workflow-repo");
    await user.clear(screen.getByLabelText(/default branch/i));
    await user.type(screen.getByLabelText(/default branch/i), "main");
    await user.type(screen.getByLabelText(/additional context/i), "ticket=PLAT-123");

    await user.click(screen.getByRole("button", { name: /launch spec workflow/i }));

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(2);
    });

    expect(fetchMock).toHaveBeenLastCalledWith(
      "/api/jobs",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({
          projectName: "Implementation Job",
          outputDirectory: "/tmp/out",
          artifactIds: ["artifact-1"],
          requireHumanApproval: true,
          outputTargets: ["markdown_spec", "structured_json"],
          implementationRequest: {
            sdk: "python",
            repoOwner: "acme",
            repoName: "workflow-repo",
            repoVisibility: "private",
            defaultBranch: "main",
            additionalContext: { ticket: "PLAT-123" },
          },
        }),
      }),
    );
  });
});
