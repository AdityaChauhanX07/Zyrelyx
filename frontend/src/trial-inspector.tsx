import { useEffect, useRef, useState } from "react";
import type { ScenarioRun } from "./api";
import { RunDetails } from "./run-result";

interface TrialInspectorProps {
  title: string;
  detail: string;
  trials: { label: string; run: ScenarioRun }[];
  initial?: number;
  showProposals: boolean;
  onBack: () => void;
}

export function TrialInspector({ title, detail, trials, initial = 0, showProposals, onBack }: TrialInspectorProps) {
  const [index, setIndex] = useState(initial);
  const heading = useRef<HTMLHeadingElement>(null);
  const { run } = trials[index];

  useEffect(() => {
    const opener = document.activeElement;
    heading.current?.focus();
    return () => {
      if (opener instanceof HTMLElement) opener.focus();
    };
  }, []);

  return (
    <div className="suite-inspector">
      <section className="panel" aria-labelledby="trial-title">
        <button type="button" className="link muted" onClick={onBack}>Back to results</button>
        <h2 className="trial-title" id="trial-title" ref={heading} tabIndex={-1}>{title}</h2>
        <p className="muted">{detail}</p>
        <div className="trial-picker" role="group" aria-label="Trials">
          {trials.map((trial, position) => (
            <button key={trial.run.trace_id} type="button" aria-pressed={position === index}
              onClick={() => setIndex(position)}>
              {trial.label}, {trial.run.passed ? "passed" : "failed"}
            </button>
          ))}
        </div>
      </section>
      <RunDetails key={run.trace_id} result={run} showProposals={showProposals} />
    </div>
  );
}
