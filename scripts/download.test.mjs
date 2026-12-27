import { expect, it } from 'vitest'
import { download } from './download.mjs'

const file = { ok: true, status: 200, arrayBuffer: () => Buffer.from('the file') }

/** Answers with each of these in turn, and counts how often it was asked. */
function server(...answers) {
  const get = async () => {
    const answer = answers[Math.min(get.asked++, answers.length - 1)]
    if (answer instanceof Error) throw answer
    return answer
  }
  get.asked = 0
  return get
}

it('asks again after an answer that may be another one the next time', async () => {
  const get = server({ ok: false, status: 504 }, new Error('connection lost'), { ok: false, status: 429 }, file)
  expect(String(await download('x', { wait: 0, get }))).toBe('the file')
  expect(get.asked).toBe(4)
})

it('gives up, saying why, on a file that is not there and on a server that stays away', async () => {
  const missing = server({ ok: false, status: 404 })
  await expect(download('x', { wait: 0, get: missing })).rejects.toThrow('HTTP 404')
  expect(missing.asked).toBe(1)
  const away = server({ ok: false, status: 503 })
  await expect(download('x', { wait: 0, get: away })).rejects.toThrow('HTTP 503')
  expect(away.asked).toBeGreaterThan(2)
})
