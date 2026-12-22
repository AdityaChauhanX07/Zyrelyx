import type { ScenarioRun } from "./api";

export function TrialMarks({ trials, total = trials.length }: { trials: ScenarioRun[]; total?: number }) {
  return (
    <span className="trial-marks" aria-hidden="true">
      {Array.from({ length: total }, (_, index) => <i key={index} data-passed={trials[index]?.passed} />)}
    </span>
  );
}
