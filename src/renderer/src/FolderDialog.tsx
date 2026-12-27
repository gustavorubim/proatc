import { type SubmitEvent, useState } from 'react'

/** The start waits for this: X-Plane was not where its installer said. */
export function FolderDialog({
  problem,
  onChoose,
  onFolder
}: {
  /** Why the folder last given was not taken. */
  problem: string | null
  /** The system's own folder picker; null when it was closed without choosing. */
  onChoose: () => Promise<string | null>
  onFolder: (path: string) => void
}) {
  const [path, setPath] = useState('')
  const submit = (event: SubmitEvent): void => {
    event.preventDefault()
    if (path.trim()) onFolder(path.trim())
  }
  const choose = async (): Promise<void> => {
    const chosen = await onChoose()
    if (!chosen) return
    setPath(chosen)
    onFolder(chosen)
  }
  return (
    <div className="scrim">
      <form className="dialog" onSubmit={submit}>
        <h2>Where is X-Plane 12?</h2>
        <p>
          Pro ATC reads the airports and the navigation data from the X-Plane folder, and did not find it by itself.
          Choose the folder that holds X-Plane. It is only read.
        </p>
        <input
          placeholder="The X-Plane 12 folder"
          aria-label="The X-Plane 12 folder"
          value={path}
          onChange={(event) => setPath(event.target.value)}
          spellCheck={false}
        />
        {problem && (
          <p className="key-result key-bad" role="status">
            {problem}
          </p>
        )}
        <div className="row">
          <button type="button" onClick={() => void choose()}>
            Choose a folder…
          </button>
          <button type="submit" className="primary" disabled={!path.trim()}>
            Use this folder
          </button>
        </div>
      </form>
    </div>
  )
}
