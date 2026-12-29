import { type ReactNode, useEffect, useState } from 'react'

// The text of a release's notes, as GitHub shows it: the few things the notes use, and no more. Everything becomes text
// in elements made here, never markup of its own, so nothing in the notes can run. The pictures are fetched by the app
// (main/whatsNew.ts), which takes the project's own and no others.

const INLINE = /`([^`]+)`|\*\*(.+?)\*\*|\[([^\]]+)\]\((https:\/\/[^)\s]+)\)|(?<![\w/])_([^_]+)_(?!\w)/

/** The words of a line, with what is bold, slanted, code or a link. */
function words(text: string): ReactNode[] {
  const out: ReactNode[] = []
  let rest = text
  for (let found = INLINE.exec(rest); found; found = INLINE.exec(rest)) {
    const [whole, code, bold, label, link, slanted] = found
    if (found.index) out.push(rest.slice(0, found.index))
    const key = out.length
    if (code !== undefined) out.push(<code key={key}>{code}</code>)
    else if (bold !== undefined) out.push(<strong key={key}>{words(bold)}</strong>)
    else if (label !== undefined)
      out.push(
        <a key={key} href={link} target="_blank" rel="noreferrer">
          {words(label)}
        </a>
      )
    else if (slanted !== undefined) out.push(<em key={key}>{words(slanted)}</em>)
    rest = rest.slice(found.index + whole.length)
  }
  if (rest) out.push(rest)
  return out
}

/** A picture, once the app has it; its words where it cannot be had. */
function Picture({ from, says }: { from: string; says: string }) {
  const [data, setData] = useState<string | null>(null)
  useEffect(() => {
    let wanted = true
    void window.proatc?.notePicture(from).then((found) => {
      if (wanted) setData(found)
    })
    return () => {
      wanted = false
    }
  }, [from])
  return data ? <img src={data} alt={says} title={says} /> : <p className="muted">{says}</p>
}

const HEADING = /^#{1,6}\s+(.*)$/
const PICTURE = /^!\[(.*)\]\((\S+)\)$/
const ITEM = /^(\s*)(?:[-*]|(\d+)\.)\s+(.*)$/
const QUOTE = /^>\s?(.*)$/
const ROW = /^\|(.*)\|$/
const RULED = /^\|[\s:|-]+\|$/

interface Item {
  text: string
  under: string[]
}

function list(items: Item[], start: number | null, key: number): ReactNode {
  const entries = items.map((item, at) => (
    <li key={at}>
      {words(item.text)}
      {item.under.length > 0 && (
        <ul>
          {item.under.map((text, below) => (
            <li key={below}>{words(text)}</li>
          ))}
        </ul>
      )}
    </li>
  ))
  return start === null ? (
    <ul key={key}>{entries}</ul>
  ) : (
    <ol key={key} start={start}>
      {entries}
    </ol>
  )
}

const cells = (row: string): string[] =>
  (ROW.exec(row)?.[1] ?? '').split(/(?<!\\)\|/).map((cell) => cell.trim().replaceAll('\\|', '|'))

function table(rows: string[], key: number): ReactNode {
  const [head, ...body] = rows.filter((row) => !RULED.test(row)).map(cells)
  return (
    <table key={key}>
      <thead>
        <tr>
          {head?.map((cell, at) => (
            <th key={at}>{words(cell)}</th>
          ))}
        </tr>
      </thead>
      <tbody>
        {body.map((row, at) => (
          <tr key={at}>
            {row.map((cell, column) => (
              <td key={column}>{words(cell)}</td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  )
}

export function ReleaseText({ text }: { text: string }) {
  const lines = text.split('\n').map((line) => line.trimEnd())
  const out: ReactNode[] = []
  let at = 0
  /** The lines from here on that are of this kind. */
  const run = (kind: RegExp): string[] => {
    const from = at
    while (at < lines.length && kind.test(lines[at] ?? '')) at += 1
    return lines.slice(from, at)
  }
  while (at < lines.length) {
    const line = lines[at] ?? ''
    const key = out.length
    const picture = PICTURE.exec(line)
    const heading = HEADING.exec(line)
    const item = ITEM.exec(line)
    if (!line) at += 1
    else if (heading) {
      out.push(<h4 key={key}>{words(heading[1] ?? '')}</h4>)
      at += 1
    } else if (picture) {
      out.push(<Picture key={key} says={picture[1] ?? ''} from={picture[2] ?? ''} />)
      at += 1
    } else if (item) {
      const items: Item[] = []
      const start = item[2] ? Number(item[2]) : null
      for (let next = ITEM.exec(lines[at] ?? ''); next; next = ITEM.exec(lines[at] ?? '')) {
        const last = items.at(-1)
        if (next[1] && last) last.under.push(next[3] ?? '')
        else if (last && Boolean(next[2]) !== (start !== null)) break
        else items.push({ text: next[3] ?? '', under: [] })
        at += 1
      }
      out.push(list(items, start, key))
    } else if (QUOTE.test(line)) {
      const quoted = run(QUOTE).map((each) => QUOTE.exec(each)?.[1] ?? '')
      out.push(<blockquote key={key}>{words(quoted.join(' '))}</blockquote>)
    } else if (line.startsWith('```')) {
      const end = lines.findIndex((each, index) => index > at && each.startsWith('```'))
      const last = end < 0 ? lines.length : end
      out.push(<pre key={key}>{lines.slice(at + 1, last).join('\n')}</pre>)
      at = last + 1
    } else if (ROW.test(line)) {
      out.push(table(run(ROW), key))
    } else {
      const paragraph: string[] = []
      while (at < lines.length) {
        const next = lines[at] ?? ''
        const other = [HEADING, PICTURE, ITEM, QUOTE, ROW].some((kind) => kind.test(next)) || next.startsWith('```')
        if (!next || (other && paragraph.length)) break
        paragraph.push(next)
        at += 1
      }
      out.push(<p key={key}>{words(paragraph.join(' '))}</p>)
    }
  }
  return <>{out}</>
}
