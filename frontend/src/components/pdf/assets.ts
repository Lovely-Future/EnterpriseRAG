// Vite fingerprints each PDF.js resource. Resolve the worker's file requests against that manifest.
const assets = import.meta.glob<string>(
  '/node_modules/pdfjs-dist/{cmaps/*.bcmap,standard_fonts/*.{pfb,ttf},wasm/*.{wasm,js}}',
  { eager: true, query: '?url&no-inline', import: 'default' },
)
const folders = { cMapUrl: 'cmaps', standardFontDataUrl: 'standard_fonts', wasmUrl: 'wasm' }
export class PdfAssets {
  async fetch({ kind, filename }: { kind: keyof typeof folders; filename: string }) {
    const url = assets['/node_modules/pdfjs-dist/' + folders[kind] + '/' + filename]
    if (!url) throw new Error('缺少 PDF 字体或解码资源')
    const response = await fetch(url)
    if (!response.ok) throw new Error('无法加载 PDF 渲染资源')
    return new Uint8Array(await response.arrayBuffer())
  }
}
