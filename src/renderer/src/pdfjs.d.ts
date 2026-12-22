// pdf.js types only its main build; the one for older browsers is the same library.
declare module 'pdfjs-dist/legacy/build/pdf.min.mjs' {
  export * from 'pdfjs-dist'
}
