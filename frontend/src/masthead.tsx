import type { ReactNode } from "react";

interface MastheadProps<View extends string> {
  subject: string;
  label: string;
  views: Record<View, string>;
  current: View;
  onSelect: (view: View) => void;
  status?: ReactNode;
  children?: ReactNode;
}

export function Masthead<View extends string>({
  subject, label, views, current, onSelect, status, children,
}: MastheadProps<View>) {
  return (
    <header className="masthead">
      <div className="masthead-inner">
        <p className="brand"><strong>Breakwater</strong><span aria-hidden="true">/</span>{subject}</p>
        {status}
      </div>
      <nav className="work-nav" aria-label={label}>
        <div className="work-nav-inner">
          {(Object.entries(views) as [View, string][]).map(([view, title]) => (
            <button key={view} type="button" aria-current={view === current ? "page" : undefined}
              onClick={() => onSelect(view)}>{title}</button>
          ))}
          {children}
        </div>
      </nav>
    </header>
  );
}
