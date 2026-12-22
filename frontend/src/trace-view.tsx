import { useEffect, useRef } from "react";
import type { KeyboardEvent, MouseEvent } from "react";
import type { ExecutionTrace } from "./api";
import { checkLabel, duration, label, words } from "./labels";

type Span = ExecutionTrace["spans"][number];
type Interval = { start: number; end: number };

// Retry waits dwarf the work around them. A wait longer than all the work is drawn at this share of it.
const WAIT_SHARE = 0.2;

export function spanAnchor(traceId: string, position: number) {
  return `trace-${traceId}-span-${position + 1}`;
}

export function defaultSpan(spans: Span[]) {
  const fault = spans.findIndex((span) => span.kind === "fault");
  return Math.max(0, fault >= 0 ? fault : spans.findIndex((span) => span.outcome === "failed_check" && span.kind === "check"));
}

function spanOutcome(span: Span) {
  return span.http_status ? `HTTP ${span.http_status}` : words(span.outcome);
}

function spanIntervals(spans: Span[]): Interval[] | null {
  const origin = spans[0]?.monotonic_start_ns;
  if (origin == null || spans.some((span) => span.monotonic_start_ns == null)) return null;
  return spans.map((span) => {
    const start = (span.monotonic_start_ns! - origin) / 1e6;
    return { start, end: start + span.duration_ms };
  });
}

function spanDepths(intervals: Interval[]) {
  const open: number[] = [];
  return intervals.map(({ start, end }) => {
    while (open.length && open[open.length - 1] <= start) open.pop();
    return open.push(end) - 1;
  });
}

function timeScale(intervals: Interval[]) {
  const busy: Interval[] = [];
  for (const { start, end } of intervals) {
    const last = busy.at(-1);
    if (last && start <= last.end) last.end = Math.max(last.end, end);
    else busy.push({ start, end });
  }
  const work = busy.reduce((total, { start, end }) => total + end - start, 0);
  let removed = 0;
  const periods = busy.map(({ start, end }, index) => {
    const idle = index ? start - busy[index - 1].end : 0;
    const waited = idle > work ? idle : 0;
    if (waited) removed += waited - WAIT_SHARE * work;
    return { start, removed, end: end - removed, waited };
  });
  const origin = periods[0].start;
  const length = periods[periods.length - 1].end - origin;
  const percent = (time: number) => {
    const period = periods.filter(({ start }) => time >= start).at(-1) ?? periods[0];
    return (100 * (time - period.removed - origin)) / length;
  };
  const waits = periods.filter(({ waited }) => waited).map(({ start, waited }) => {
    const width = (100 * WAIT_SHARE * work) / length;
    return { waited, left: percent(start) - width, width };
  });
  return { percent, waits };
}

interface TraceViewProps {
  trace: ExecutionTrace;
  selected: number;
  onSelect: (position: number) => void;
}

function Timeline({ spans, intervals, selected, onSelect }: {
  spans: Span[]; intervals: Interval[]; selected: number; onSelect: (position: number) => void;
}) {
  const drawn = spans.flatMap((span, position) => span.kind === "scenario" ? [] : [{ span, position, ...intervals[position] }]);
  if (!drawn.length) return null;
  const { percent, waits } = timeScale(drawn);
  const bars = drawn.filter(({ span }) => span.kind !== "fault");
  const faults = drawn.filter(({ span }) => span.kind === "fault");

  // Most bars are a few pixels wide, so a click that misses them all picks the nearest call.
  function selectAt(event: MouseEvent<HTMLDivElement>) {
    const target = (event.target as Element).closest<HTMLElement>("[data-position]");
    if (target) return onSelect(Number(target.dataset.position));
    const { left, width } = event.currentTarget.getBoundingClientRect();
    const at = (100 * (event.clientX - left)) / width;
    const distance = ({ start, end }: Interval) => Math.max(percent(start) - at, at - percent(end), 0);
    const calls = bars.filter(({ span }) => span.kind !== "attempt");
    onSelect((calls.length ? calls : bars).reduce((best, bar) => distance(bar) < distance(best) ? bar : best).position);
  }

  return (
    <>
      <div className="timeline" role="img" onClick={selectAt}
        aria-label={`Timeline of ${spans.length} spans over ${duration(spans[0].duration_ms)}`}>
        {waits.map(({ left, width, waited }) => (
          <span key={left} className="timeline-wait" style={{ left: `${left}%`, width: `${width}%` }}>{duration(waited)} wait</span>
        ))}
        {faults.map(({ span, position, start }) => (
          <span key={position} className="timeline-fault" data-position={position} data-selected={position === selected}
            data-side={percent(start) > 50 ? "left" : "right"}
            style={{ left: `${percent(start)}%` }}>
            <span>{words(span.name)}</span>
          </span>
        ))}
        {bars.map(({ span, position, start, end }) => (
          <span key={position} className="timeline-bar" data-kind={span.kind} data-outcome={span.outcome}
            data-position={position} data-selected={position === selected}
            style={{ left: `${percent(start)}%`, width: `${percent(end) - percent(start)}%` }} />
        ))}
      </div>
      <ul className="timeline-key" aria-label="Timeline colors">
        <li data-kind="attempt">Attempt</li>
        <li data-kind="tool">Tool call</li>
        <li data-kind="policy">Rule or check</li>
        <li data-kind="failed">Failed</li>
        {faults.length > 0 && <li data-kind="fault">Injected fault</li>}
      </ul>
    </>
  );
}

function SpanDetails({ span, start }: { span: Span; start: number | undefined }) {
  const facts: [string, string | null | undefined][] = [
    ["Kind", label(span.kind)],
    ["Outcome", label(spanOutcome(span))],
    ["Record", span.reference],
    ["Started", start === undefined ? null : `${duration(start)} into the trial`],
    ["Took", duration(span.duration_ms)],
    ["Retry-After", span.retry_after_seconds == null ? null : `${span.retry_after_seconds} s`],
    ["Rule decision", span.policy_effect && label(span.policy_effect)],
    ["Rules matched", span.rule_ids?.join(", ")],
    ["Provider", span.provider],
    ["Model", span.model],
  ];
  return (
    <div className="span-details">
      <h3 className="check-name">{checkLabel(span.name)}</h3>
      {span.check_detail && <p data-outcome={span.outcome}>{span.check_detail}</p>}
      <dl className="fact-list">
        {facts.map(([name, value]) => value && (
          <div key={name}><dt>{name}</dt><dd>{value}</dd></div>
        ))}
      </dl>
    </div>
  );
}

export function TraceView({ trace, selected, onSelect }: TraceViewProps) {
  const { id, spans } = trace;
  const intervals = spanIntervals(spans);
  const depths = intervals && spanDepths(intervals);
  const list = useRef<HTMLOListElement>(null);

  // scrollIntoView would move the page along with the list.
  useEffect(() => {
    const item = list.current?.children[selected];
    if (list.current && item instanceof HTMLElement) {
      list.current.scrollTop = item.offsetTop - (list.current.clientHeight - item.offsetHeight) / 2;
    }
  }, [selected]);

  function moveSelection(event: KeyboardEvent<HTMLOListElement>) {
    const next = event.key === "ArrowDown" ? selected + 1 : event.key === "ArrowUp" ? selected - 1 : -1;
    if (!spans[next]) return;
    event.preventDefault();
    onSelect(next);
    document.getElementById(spanAnchor(id, next))?.focus();
  }

  return (
    <>
      {intervals && <Timeline spans={spans} intervals={intervals} selected={selected} onSelect={onSelect} />}
      <div className="trace-split">
        <ol className="span-list" ref={list} aria-label="Spans. Use the up and down arrow keys to move between them." onKeyDown={moveSelection}>
          {spans.map((span, position) => (
            <li key={position}>
              <button
                type="button"
                id={spanAnchor(id, position)}
                data-kind={span.kind}
                data-outcome={span.outcome}
                aria-pressed={position === selected}
                tabIndex={position === selected ? 0 : -1}
                style={{ paddingInlineStart: `${0.75 + (depths?.[position] ?? 0) * 1.1}rem` }}
                onClick={() => onSelect(position)}
              >
                <span className="mono">{span.name}</span>
                <span className="span-reference mono">{span.reference}</span>
                <span className="span-result">{span.outcome === "ok" ? duration(span.duration_ms) : spanOutcome(span)}</span>
              </button>
            </li>
          ))}
        </ol>
        {spans[selected] && <SpanDetails span={spans[selected]} start={intervals?.[selected].start} />}
      </div>
    </>
  );
}
