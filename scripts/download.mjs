// The one way a build script downloads anything (eslint.config.mjs keeps `fetch` out of the others): GitHub now and then
// answers with a 504, and a release build ended there.

/** The file, asked for again a few times. Throws, saying why, when it cannot be had. */
export async function download(url, { tries = 4, wait = 10_000, get = fetch } = {}) {
  for (let left = tries - 1; ; left--) {
    let problem
    try {
      const response = await get(url)
      if (response.ok) return Buffer.from(await response.arrayBuffer())
      problem = `HTTP ${response.status}`
      if (response.status < 500 && response.status !== 429) left = 0 // not there: asking again changes nothing
    } catch (error) {
      problem = error.message
    }
    if (left <= 0) throw new Error(`Download failed: ${problem}`)
    console.log(`Download failed (${problem}), trying again`)
    await new Promise((again) => setTimeout(again, wait))
  }
}
