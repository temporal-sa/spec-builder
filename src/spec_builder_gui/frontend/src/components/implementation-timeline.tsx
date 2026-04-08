import type { ImplementationState } from "../types";

const IMPLEMENTATION_PHASES = [
  ["resolving_template", "Resolve Template"],
  ["creating_repository", "Create Repository"],
  ["preparing_workspace", "Prepare Workspace"],
  ["writing_context_files", "Write Context Files"],
  ["running_codex", "Run Codex"],
  ["running_validation", "Run Validation"],
  ["publishing_branch", "Publish Branch"],
  ["awaiting_review", "Awaiting Review"],
  ["succeeded", "Succeeded"],
] as const;

function phaseStatus(
  implementation: ImplementationState,
  phase: (typeof IMPLEMENTATION_PHASES)[number][0],
): "not_started" | "running" | "completed" | "failed" {
  const currentIndex = IMPLEMENTATION_PHASES.findIndex(([value]) => value === implementation.phase);
  const phaseIndex = IMPLEMENTATION_PHASES.findIndex(([value]) => value === phase);

  if (implementation.status === "failed") {
    if (implementation.phase === phase) {
      return "failed";
    }
    return phaseIndex < currentIndex ? "completed" : "not_started";
  }
  if (implementation.status === "cancelled") {
    return phaseIndex < currentIndex ? "completed" : "not_started";
  }
  if (implementation.status === "needs_review" && phase === "awaiting_review") {
    return "completed";
  }
  if (implementation.status === "succeeded" && phase === "succeeded") {
    return "completed";
  }
  if (currentIndex === -1) {
    return phase === "resolving_template" && implementation.status === "queued"
      ? "running"
      : "not_started";
  }
  if (phaseIndex < currentIndex) {
    return "completed";
  }
  if (phaseIndex === currentIndex) {
    return "running";
  }
  return "not_started";
}

export function ImplementationTimeline({ implementation }: { implementation: ImplementationState }) {
  return (
    <ol className="timeline-list">
      {IMPLEMENTATION_PHASES.map(([phase, label]) => {
        const status = phaseStatus(implementation, phase);
        return (
          <li key={phase} className={`timeline-item is-${status.replace(/_/g, "-")}`}>
            <div className="timeline-dot" aria-hidden="true" />
            <div className="timeline-copy">
              <strong>{label}</strong>
              <span className="timeline-status">{status.replace(/_/g, " ")}</span>
            </div>
          </li>
        );
      })}
    </ol>
  );
}
