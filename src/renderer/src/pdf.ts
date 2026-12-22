import type { PDFDocumentLoadingTask, PDFDocumentProxy } from 'pdfjs-dist'
// The build for older browsers: the charts are read on tablets too.
import workerUrl from 'pdfjs-dist/legacy/build/pdf.worker.min.mjs?url'

/** The bytes of a file sent in base64. */
export function fromBase64(text: string): Uint8Array {
  return Uint8Array.from(atob(text), (character) => character.charCodeAt(0))
}

/** Open a PDF. The library that draws it is loaded with the first one: a window that opens no chart does without. */
export async function openPdf(data: string): Promise<{ task: PDFDocumentLoadingTask; pdf: PDFDocumentProxy }> {
  const library = await import('pdfjs-dist/legacy/build/pdf.min.mjs')
  library.GlobalWorkerOptions.workerSrc = workerUrl
  const task = library.getDocument({ data: fromBase64(data), enableXfa: false })
  return { task, pdf: await task.promise }
}
