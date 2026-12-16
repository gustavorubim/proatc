// What the window shows while the engine starts: how far it has got, and how much it downloads when it does, as
// that is why a first start takes long. What it is loading is in the engine's log and the journal. Failures are not shown here: they are lines of their own.

/** "480 MB", "1.9 GB". */
export function sizeText(megabytes: number): string {
  return megabytes < 1000 ? `${Math.round(megabytes)} MB` : `${(megabytes / 1000).toFixed(1)} GB`
}

export function StartupProgress({ percent, downloadMb = 0 }: { percent: number; downloadMb?: number }) {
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
      {downloadMb > 0 && <div className="starting-note">Downloading {sizeText(downloadMb)}, this once</div>}
    </div>
  )
}
