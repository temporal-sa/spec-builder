# Temporal Python SDK Project Template

![GitHub CI](https://github.com/kawofong/temporal-python-template/actions/workflows/ci.yml/badge.svg)
[![Code Coverage](https://img.shields.io/codecov/c/github/kawofong/temporal-python-template.svg?maxAge=86400)](https://codecov.io/github/kawofong/temporal-python-template?branch=master)
[![GitHub License](https://img.shields.io/github/license/kawofong/temporal-python-template)](https://github.com/kawofong/temporal-python-template/blob/main/LICENSE)

## Introduction

A modern, production-ready template for building Temporal applications using the [Temporal Python SDK](https://docs.temporal.io/dev-guide/python). The repository now includes a `spec_builder` workflow package plus a local GUI stack that turns local artifacts into an implementation-ready Temporal specification with structured review checkpoints and persisted outputs.

## What's Included

- Complete testing setup with async support and coverage enforcement
- Pre-configured development tooling with Ruff, Poe, and pre-commit
- Documentation for Temporal patterns and testing
- [AGENTS.md](https://agents.md/) guidance for coding agents working in the repo
- A `src/workflows/spec_builder/` workflow package with typed models, child workflows, Gemma-backed local stages, local OCR, and tests
- A `src/spec_builder_gui/` local web app backend and React frontend for job submission, review, and revision flows

## Getting Started

### Prerequisites

- [uv](https://docs.astral.sh/uv/)
- [Temporal CLI](https://docs.temporal.io/cli#install)
- [Ollama](https://ollama.com/) for local Gemma execution
- `GEMINI_API_KEY` or `GOOGLE_API_KEY` only if you want Gemini fallback for acquisition

### Local Environment

The stage executor and OCR adapters now load the nearest project `.env` automatically via `python-dotenv`, without overriding variables that are already exported in the shell. By default, structured generation, retrieval embeddings, and OCR all target the strongest discovered local `gemma-4-31b-it` variant.

Example:

```bash
SPEC_BUILDER_OLLAMA_BASE_URL=http://127.0.0.1:11434/v1
SPEC_BUILDER_OLLAMA_MODEL_PATTERN=gemma-4-31b-it
# Optional: pin an exact model id instead of auto-discovery.
# SPEC_BUILDER_OLLAMA_GENERATION_MODEL=gemma-4-31b-it
# SPEC_BUILDER_OLLAMA_EMBEDDING_MODEL=gemma-4-31b-it
SPEC_BUILDER_LOCAL_OCR_BASE_URL=http://127.0.0.1:11434/v1
SPEC_BUILDER_LOCAL_OCR_MODEL_PATTERN=gemma-4-31b-it
# Optional Gemini fallback for acquisition failures or unsupported local OCR inputs.
# GEMINI_API_KEY=your-key-here
```

### Quick Start

1. **Clone and set up the project**

   ```bash
   git clone https://github.com/kawofong/temporal-python-template.git
   cd temporal-python-template
   uv sync --dev
   ```

1. **Install development hooks**

   ```bash
   uv run poe pre-commit-install
   ```

1. **Start Temporal**

   ```bash
   temporal server start-dev
   ```

1. **Run the spec builder worker**

   ```bash
   export SPEC_BUILDER_OLLAMA_MODEL_PATTERN=gemma-4-31b-it
   uv run -m src.workflows.spec_builder.worker
   ```

1. **Build the local GUI frontend**

   ```bash
   cd src/spec_builder_gui/frontend
   npm install
   npm run build
   cd ../../.   cd ../../...
   ```

1. **Run the local GUI backend**

   ```bash
   uv run -m src.spec_builder_gui.server
   ```

1. **Open the GUI**

   Visit `http://127.0.0.1:8080`. The worker and the GUI backend are separate processes, so both must be running.

1. **Execute the sample spec builder workflow directly**

   ```bash
   uv run -m src.workflows.spec_builder.spec_builder_workflow
   ```

1. **Run the tests**

   ```bash
   uv run poe test
   ```

## Spec Builder Workflow

The workflow package lives in [`src/workflows/spec_builder/`](./src/workflows/spec_builder/) and is the backend contract for the local GUI in [`src/spec_builder_gui/`](./src/spec_builder_gui/). The workflow exposes stable queries and signals so the GUI can submit jobs, poll status, preview drafts, answer clarification requests, approve or reject results, cancel runs, and launch revision jobs from prior output.

### What It Does

- Accepts a typed `SpecBuilderInput` with local artifact references, user intent, output targets, and an output directory
- Normalizes local markdown, text, image, diagram, slide, and PDF-like inputs into a persisted acquisition bundle
- Produces structured extraction and intent classification outputs before drafting
- Reviews the draft against Temporal best practices using a local best-practices corpus
- Supports bounded revision loops, clarification pauses, human approval gates, and cancellation
- Materializes final outputs into both `.spec_builder_runtime/<job_id>/` and the requested local `output_directory`

### Fixed Stage Pipeline

The parent workflow coordinates seven fixed stages in this order:

1. `acquire_content` activity
1. `run_structured_extraction` activity
1. `run_intent_classification` activity
1. `run_extraction_critic` activity
1. `run_draft_spec` activity
1. `TemporalBestPracticesReviewWorkflow` child workflow
1. `run_supervisor_decision` activity

The supervisor can:

- accept the draft
- request a draft-only revision
- request a restart from acquisition/extraction
- ask for human clarification

When `requireHumanApproval` is enabled, a supervisor `accept` moves the workflow into a human approval wait state until `approve_draft` or `reject_draft` is received. The GUI can also send `force_finalize_draft` to finalize the current reviewed draft with an explicit human override note, even when high-severity best-practices violations are still present.

### GUI-Ready Workflow API

Queries:

- `get_status`
- `get_live_state`
- `get_current_phase`
- `get_current_draft`
- `get_open_questions`
- `get_best_practices_violations`
- `get_traceability_summary`

Signals:

- `submit_clarification`
- `approve_draft`
- `force_finalize_draft`
- `reject_draft`
- `cancel_job`

These handlers are the live integration surface used by the same-machine GUI status panel and review surface.

## Spec Builder GUI

The GUI backend and frontend live under [`src/spec_builder_gui/`](./src/spec_builder_gui/). The browser talks only to the local `aiohttp` backend, which persists GUI job metadata under `.spec_builder_runtime/gui/` and proxies Temporal workflow operations.

### Backend API

- `POST /api/artifacts`: upload one PDF or image artifact into local runtime storage
- `POST /api/jobs`: create and start a `SpecBuilderWorkflow`
- `GET /api/jobs`: list and refresh jobs
- `GET /api/jobs/:jobId`: load job detail, current draft markdown, stage state, violations, and review actions
- `POST /api/jobs/:jobId/review`: approve, reject, force-finalize, clarify, or cancel an active job
- `POST /api/jobs/:jobId/revise`: create a linked revision job from prior output plus revision notes
- `GET /api/jobs/:jobId/download`: download final markdown output
- `POST /api/system/pick-output-directory`: attempt a native local directory picker on supported hosts

### Frontend Views

- `New Job`: upload artifacts, set the output directory, and launch a workflow
- `Jobs`: browse active and historical jobs with search and status filters
- `Job Detail`: inspect live phase/timeline state, markdown drafts, violations, and review controls
- `Past Specs`: browse completed, failed, and cancelled jobs and launch revisions

### Frontend Development

```bash
cd src/spec_builder_gui/frontend
npm install
npm test
npm run build
```

### Runtime Outputs

The workflow persists large artifacts under `.spec_builder_runtime/<job_id>/` using stage-specific folders such as:

- `raw`
- `normalized`
- `acquisition`
- `extraction`
- `drafts`
- `review`
- `clarifications`
- `corpus`
- `final`

The final persistence step writes real local files into the requested `output_directory`, including:

- `spec.md`
- `spec.json`
- `traceability.json`
- `best_practices_review.json`
- `issues.json`

### Ollama Configuration

Runtime configuration for the non-acquisition stages is handled by [`src/workflows/spec_builder/ollama_executor.py`](./src/workflows/spec_builder/ollama_executor.py). By default, it auto-selects the strongest discovered `gemma-4-31b-it` model from the configured Ollama endpoint and uses that same model for both structured generation and retrieval embeddings unless you pin explicit overrides.

Optional overrides:

- `SPEC_BUILDER_OLLAMA_BASE_URL`
- `SPEC_BUILDER_OLLAMA_API_KEY`
- `SPEC_BUILDER_OLLAMA_REQUEST_TIMEOUT_SECONDS`
- `SPEC_BUILDER_OLLAMA_MAX_ATTEMPTS`
- `SPEC_BUILDER_OLLAMA_MODEL_PATTERN`
- `SPEC_BUILDER_OLLAMA_GENERATION_MODEL`
- `SPEC_BUILDER_OLLAMA_EMBEDDING_MODEL`
- `SPEC_BUILDER_OLLAMA_STRUCTURED_EXTRACTION_MODEL`
- `SPEC_BUILDER_OLLAMA_INTENT_CLASSIFICATION_MODEL`
- `SPEC_BUILDER_OLLAMA_EXTRACTION_CRITIC_MODEL`
- `SPEC_BUILDER_OLLAMA_DRAFT_SPEC_MODEL`
- `SPEC_BUILDER_OLLAMA_BEST_PRACTICES_REVIEW_MODEL`
- `SPEC_BUILDER_OLLAMA_SUPERVISOR_DECISION_MODEL`

### Local OCR Configuration

Image- and PDF-based acquisition now attempt local OCR first via [`src/workflows/spec_builder/local_ocr_executor.py`](./src/workflows/spec_builder/local_ocr_executor.py). The adapter expects an OpenAI-compatible local endpoint and auto-selects the strongest discovered `gemma-4-31b-it` variant before falling back to Gemini if local OCR is unavailable.

Optional overrides:

- `SPEC_BUILDER_LOCAL_OCR_BASE_URL`
- `SPEC_BUILDER_LOCAL_OCR_API_KEY`
- `SPEC_BUILDER_LOCAL_OCR_MODEL`
- `SPEC_BUILDER_LOCAL_OCR_MODEL_PATTERN`
- `SPEC_BUILDER_LOCAL_OCR_PDF_PAGE_LIMIT`
- `SPEC_BUILDER_LOCAL_OCR_TIMEOUT_SECONDS`
- `GEMINI_API_KEY` or `GOOGLE_API_KEY` for fallback acquisition via Gemini

### Package Layout

- [`src/workflows/spec_builder/custom_types.py`](./src/workflows/spec_builder/custom_types.py): typed Pydantic contracts for workflow state, signals, queries, and stage outputs
- [`src/workflows/spec_builder/spec_builder_workflow.py`](./src/workflows/spec_builder/spec_builder_workflow.py): parent workflow orchestration, queries, signals, approval gates, restart rules, and sample local execution
- [`src/workflows/spec_builder/spec_builder_activities.py`](./src/workflows/spec_builder/spec_builder_activities.py): activity boundaries for acquisition, Gemma-backed stage execution, retrieval, and final artifact persistence
- [`src/workflows/spec_builder/prompts/activity_prompts.py`](./src/workflows/spec_builder/prompts/activity_prompts.py): prompt builders for each model-backed stage
- [`src/workflows/spec_builder/ollama_executor.py`](./src/workflows/spec_builder/ollama_executor.py): Ollama adapter with Gemma auto-discovery, retries, typed parsing, embeddings, and stage model overrides
- [`src/workflows/spec_builder/gemini_executor.py`](./src/workflows/spec_builder/gemini_executor.py): Gemini adapter used for acquisition fallback when local OCR is unavailable
- [`src/workflows/spec_builder/local_ocr_executor.py`](./src/workflows/spec_builder/local_ocr_executor.py): local OpenAI-compatible OCR adapter that discovers the best available `gemma-4-31b-it` variant for image and PDF acquisition
- [`src/workflows/spec_builder/worker.py`](./src/workflows/spec_builder/worker.py): worker bootstrap for the `spec-builder-task-queue`
- [`src/workflows/spec_builder/tests/`](./src/workflows/spec_builder/tests/): workflow, activity, worker, and executor tests
- [`src/spec_builder_gui/server.py`](./src/spec_builder_gui/server.py): local `aiohttp` backend that stores GUI metadata and proxies Temporal operations
- [`src/spec_builder_gui/frontend/`](./src/spec_builder_gui/frontend/): React + TypeScript frontend for the local GUI
- [`src/spec_builder_gui/server_tests.py`](./src/spec_builder_gui/server_tests.py): backend API/service tests
- [`src/resources/sa_workflow_design_best_practices_critic_guide.md`](./src/resources/sa_workflow_design_best_practices_critic_guide.md): default Temporal best-practices review corpus

## Development

- Run tests: `uv run poe test`
- Run lint: `uv run poe lint`
- Run formatting: `uv run poe format`
- Start the worker: `uv run -m src.workflows.spec_builder.worker`
- Start the GUI backend: `uv run -m src.spec_builder_gui.server`
- Run frontend tests: `cd src/spec_builder_gui/frontend && npm test`
- Build frontend assets: `cd src/spec_builder_gui/frontend && npm run build`
- Execute the sample workflow: `uv run -m src.workflows.spec_builder.spec_builder_workflow`

## Next Steps

- See [`docs/temporal-patterns.md`](./docs/temporal-patterns.md) for advanced Temporal patterns
- See [`docs/testing.md`](./docs/testing.md) for Temporal testing guidance
- See [`DEVELOPERS.md`](./DEVELOPERS.md) for local development tips and workflows

## License

[MIT License](LICENSE).
