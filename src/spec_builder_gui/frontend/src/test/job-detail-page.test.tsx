import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

import { JobDetailPage } from "../pages/job-detail-page";
import type { JobDetail } from "../types";

function jsonResponse(payload: unknown) {
  return {
    ok: true,
    status: 200,
    json: async () => payload,
  } as Response;
}

function buildDetail(overrides: Partial<JobDetail> = {}): JobDetail {
  return {
    jobId: "job-1",
    workflowId: "workflow-1",
    projectName: "Studio Spec",
    status: "waiting_for_human",
    currentPhase: "waiting_for_approval",
    iteration: 1,
    createdAt: "2026-04-02T10:00:00Z",
    updatedAt: "2026-04-02T10:02:00Z",
    outputDirectory: "/tmp/out",
    artifacts: [],
    stages: [
      { stage: "acquire", status: "completed" },
      { stage: "extract", status: "completed" },
      { stage: "classify", status: "completed" },
      { stage: "critic", status: "completed" },
      { stage: "draft", status: "completed" },
      { stage: "best_practices_review", status: "completed" },
      { stage: "supervisor", status: "completed" },
    ],
    openQuestions: [],
    warnings: [],
    currentDraftMarkdown: "# Spec\n\nReview me.\n",
    finalSpecMarkdown: null,
    reviewFeedbackHistory: [],
    bestPracticesViolations: [],
    currentDraftMetadata: {
      draftVersion: 2,
      summary: "Second draft",
      markdownSpecUri: "file:///tmp/spec.md",
      structuredSpecUri: "file:///tmp/spec.json",
      openQuestionsCount: 0,
      assumptionCount: 1,
    },
    traceabilitySummary: {
      entries: [],
      uncoveredClaims: [],
    },
    pendingHumanAction: "approval",
    finalWorkflowStatus: null,
    artifactUris: {},
    canApprove: true,
    canReject: true,
    canProvideFeedback: false,
    canForceFinalize: false,
    canDownload: false,
    canCreateRevision: false,
    canApproveRevisionAsFinal: false,
    lastSyncedAt: "2026-04-02T10:02:00Z",
    ...overrides,
  };
}

describe("JobDetailPage", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn());
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  test("should render waiting approval controls and send approve review requests", async () => {
    const fetchMock = vi.mocked(fetch);
    fetchMock
      .mockResolvedValueOnce(jsonResponse(buildDetail()))
      .mockResolvedValueOnce(jsonResponse(buildDetail()));

    const user = userEvent.setup();
    render(
      <MemoryRouter
        initialEntries={["/jobs/job-1"]}
        future={{
          v7_relativeSplatPath: true,
          v7_startTransition: true,
        }}
      >
        <Routes>
          <Route path="/jobs/:jobId" element={<JobDetailPage />} />
        </Routes>
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByText("Studio Spec")).toBeInTheDocument();
      expect(screen.getByRole("button", { name: /approve/i })).toBeInTheDocument();
    });

    await user.click(screen.getByRole("button", { name: /approve/i }));

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/jobs/job-1/review",
        expect.objectContaining({ method: "POST" }),
      );
    });
    expect(screen.getByText("Acquire Content")).toBeInTheDocument();
  });

  test("should retry detail polling after a transient load failure", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.mocked(fetch);
    fetchMock
      .mockRejectedValueOnce(new Error("Temporary detail failure"))
      .mockResolvedValueOnce(jsonResponse(buildDetail()));

    render(
      <MemoryRouter
        initialEntries={["/jobs/job-1"]}
        future={{
          v7_relativeSplatPath: true,
          v7_startTransition: true,
        }}
      >
        <Routes>
          <Route path="/jobs/:jobId" element={<JobDetailPage />} />
        </Routes>
      </MemoryRouter>,
    );

    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByText("Temporary detail failure")).toBeInTheDocument();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });

    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByText("Studio Spec")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  test("should render force-finalize controls and send override review requests", async () => {
    const fetchMock = vi.mocked(fetch);
    fetchMock
      .mockResolvedValueOnce(
        jsonResponse(
          buildDetail({
            status: "running",
            currentPhase: "supervisor",
            pendingHumanAction: null,
            canApprove: false,
            canReject: false,
            canForceFinalize: true,
            bestPracticesViolations: [
              {
                severity: "high",
                issue: "A high-risk determinism issue remains.",
                suggestedFix: "Move the side effect to an activity.",
              },
            ],
          }),
        ),
      )
      .mockResolvedValueOnce(
        jsonResponse(
          buildDetail({
            status: "completed",
            currentPhase: "completed",
            pendingHumanAction: null,
            canApprove: false,
            canReject: false,
            canForceFinalize: false,
            canDownload: true,
            finalSpecMarkdown: "# Final\n\nAccepted with override.\n",
            bestPracticesViolations: [
              {
                severity: "high",
                issue: "A high-risk determinism issue remains.",
                suggestedFix: "Move the side effect to an activity.",
              },
            ],
          }),
        ),
      );

    const user = userEvent.setup();
    render(
      <MemoryRouter
        initialEntries={["/jobs/job-1"]}
        future={{
          v7_relativeSplatPath: true,
          v7_startTransition: true,
        }}
      >
        <Routes>
          <Route path="/jobs/:jobId" element={<JobDetailPage />} />
        </Routes>
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /force finalize/i })).toBeInTheDocument();
    });

    await user.type(
      screen.getByRole("textbox"),
      "Accept the current draft and document the known policy risk.",
    );
    await user.click(screen.getByRole("button", { name: /force finalize/i }));

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/jobs/job-1/review",
        expect.objectContaining({ method: "POST" }),
      );
    });
    expect(fetchMock).toHaveBeenLastCalledWith(
      "/api/jobs/job-1/review",
      expect.objectContaining({
        body: JSON.stringify({
          action: "force_finalize",
          text: "Accept the current draft and document the known policy risk.",
        }),
        method: "POST",
      }),
    );
  });

  test("should show the revision launcher for a completed job", async () => {
    vi.mocked(fetch).mockResolvedValue(
      jsonResponse(
        buildDetail({
          status: "completed",
          currentPhase: "completed",
          pendingHumanAction: null,
          finalSpecMarkdown: "# Final\n\nReady.\n",
          canApprove: false,
          canReject: false,
          canForceFinalize: false,
          canCreateRevision: true,
          canApproveRevisionAsFinal: false,
          canDownload: true,
        }),
      ),
    );

    render(
      <MemoryRouter
        initialEntries={["/jobs/job-1"]}
        future={{
          v7_relativeSplatPath: true,
          v7_startTransition: true,
        }}
      >
        <Routes>
          <Route path="/jobs/:jobId" element={<JobDetailPage />} />
        </Routes>
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /create revision/i })).toBeInTheDocument();
      expect(screen.getByRole("link", { name: /download final markdown/i })).toHaveAttribute(
        "href",
        "/api/jobs/job-1/download",
      );
    });
  });

  test("should render nested implementation state when available", async () => {
    vi.mocked(fetch).mockResolvedValue(
      jsonResponse(
        buildDetail({
          status: "needs_review",
          currentPhase: "completed",
          pendingHumanAction: null,
          canApprove: false,
          canReject: false,
          canForceFinalize: false,
          canCreateRevision: true,
          canDownload: true,
          implementation: {
            enabled: true,
            request: {
              sdk: "python",
              repoOwner: "acme",
              repoName: "workflow-repo",
              repoVisibility: "private",
              defaultBranch: "main",
              additionalContext: {},
            },
            workflowId: "implementation-child-1",
            status: "needs_review",
            phase: "awaiting_review",
            repoUrl: "https://github.com/acme/workflow-repo",
            defaultBranch: "main",
            workingBranch: "codex/spec-001",
            templateId: "python-template",
            commitSha: "abc123",
            changedFiles: ["README.md"],
            codexSummary: "Codex updated the repository.",
            validationSummary: "Validation failed.",
            validationChecks: { tests: "failed" },
            publishStatus: "pushed",
            artifactUris: { codex_stdout: "file:///tmp/codex.jsonl" },
          },
        }),
      ),
    );

    render(
      <MemoryRouter
        initialEntries={["/jobs/job-1"]}
        future={{
          v7_relativeSplatPath: true,
          v7_startTransition: true,
        }}
      >
        <Routes>
          <Route path="/jobs/:jobId" element={<JobDetailPage />} />
        </Routes>
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByText("Implementation")).toBeInTheDocument();
      expect(screen.getByText("implementation-child-1")).toBeInTheDocument();
      expect(screen.getByText("Codex updated the repository.")).toBeInTheDocument();
      expect(screen.getByText("README.md")).toBeInTheDocument();
    });
  });

  test("should allow approving a closed revision into the output folder", async () => {
    const fetchMock = vi.mocked(fetch);
    fetchMock
      .mockResolvedValueOnce(
        jsonResponse(
          buildDetail({
            status: "completed",
            currentPhase: "completed",
            pendingHumanAction: null,
            parentJobId: "job-parent",
            finalSpecMarkdown: "# Final Revision\n\nReady.\n",
            canApprove: false,
            canReject: false,
            canForceFinalize: false,
            canCreateRevision: true,
            canApproveRevisionAsFinal: true,
            canDownload: false,
          }),
        ),
      )
      .mockResolvedValueOnce(
        jsonResponse(
          buildDetail({
            status: "completed",
            currentPhase: "completed",
            pendingHumanAction: null,
            parentJobId: "job-parent",
            finalSpecMarkdown: "# Final Revision\n\nReady.\n",
            canApprove: false,
            canReject: false,
            canForceFinalize: false,
            canCreateRevision: true,
            canApproveRevisionAsFinal: false,
            canDownload: true,
          }),
        ),
      );

    const user = userEvent.setup();
    render(
      <MemoryRouter
        initialEntries={["/jobs/job-1"]}
        future={{
          v7_relativeSplatPath: true,
          v7_startTransition: true,
        }}
      >
        <Routes>
          <Route path="/jobs/:jobId" element={<JobDetailPage />} />
        </Routes>
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /approve revision as final/i })).toBeInTheDocument();
    });

    await user.click(screen.getByRole("button", { name: /approve revision as final/i }));

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/jobs/job-1/approve-revision",
        expect.objectContaining({ method: "POST" }),
      );
    });
  });
});
