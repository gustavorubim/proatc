// What the window shows while the engine starts: how far it has got, and nothing about what it is loading
// (that is in the engine's log and the journal). Failures are not shown here: they are lines of their own.

export function StartupProgress({ percent }: { percent: number }) {
  const shown = Math.min(100, Math.max(0, Math.round(percent)))
  return (
    <div className="starting">
      <div className="starting-title">Starting Pro ATC</div>
      <div
        className="progress"
        role="progressbar"
        aria-label="Starting Pro ATC"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={shown}
      >
        <div className="progress-fill" style={{ width: `${shown}%` }} />
      </div>
      <div className="progress-percent">{shown}%</div>
    </div>
  )
}
