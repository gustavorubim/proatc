import type { WhatsNew } from '../../shared/protocol'
import { ReleaseText } from './ReleaseText'

const RELEASES = 'https://github.com/gustavorubim/proatc/releases'

const takeKeyboard = (notes: HTMLElement | null): void => notes?.focus()

/** "29 December 2026", from 2026-12-29. */
export function releaseDay(date: string): string {
  const day = new Date(`${date}T00:00:00Z`)
  if (Number.isNaN(day.getTime())) return ''
  return day.toLocaleDateString('en-GB', { day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC' })
}

/**
 * What a new version brings: opened by itself the first time the app runs after an upgrade, with the notes of every
 * version since the last one used here, and from the settings at any time. `news` is null when the notes were asked for
 * and could not be read.
 */
export function WhatsNewDialog({ news, onClose }: { news: WhatsNew | null; onClose: () => void }) {
  const since = news?.since && news.notes.length > 1 ? `Everything new since ${news.since}` : ''
  return (
    <div className="scrim">
      <div className="dialog whats-new" role="dialog" aria-modal="true" aria-labelledby="whats-new-title">
        <div className="settings-head">
          <div>
            <h2 id="whats-new-title">{news ? `What’s new in Pro ATC ${news.version}` : 'What’s new'}</h2>
            {since && <p>{since}</p>}
          </div>
          <button className="primary" onClick={onClose}>
            Done
          </button>
        </div>
        {/* The keyboard scrolls the notes at once, and Enter or Space, pressed for something else, closes nothing. */}
        <div className="notes" tabIndex={0} aria-label="Release notes" ref={takeKeyboard}>
          {!news && <p>The release notes could not be read. Check the internet connection, or read them on GitHub.</p>}
          {news?.notes.map((note) => (
            <section key={note.version}>
              {news.notes.length > 1 && (
                <h3>
                  {note.version} <small>{releaseDay(note.date)}</small>
                </h3>
              )}
              <ReleaseText text={note.body} />
            </section>
          ))}
          <p>
            <a href={RELEASES} target="_blank" rel="noreferrer">
              All releases on GitHub
            </a>
          </p>
        </div>
      </div>
    </div>
  )
}
