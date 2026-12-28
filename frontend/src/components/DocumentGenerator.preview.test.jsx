// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { buttonByText, click, render, waitFor } from '../test/dom'
import DocumentGenerator from './DocumentGenerator'

const doc = {
  id: 'd1',
  doc_type: 'cv',
  content: '# Title',
  created_at: '2026-12-29T00:00:00Z',
}
vi.mock('../hooks/useDocuments', () => ({
  useGenerateDocument: () => ({}),
  useDocumentLibrary: () => ({ data: { data: [doc] } }),
  usePendingDocuments: () => ({}),
  useRetryDocument: () => ({}),
  useDocumentsForJob: () => ({ data: { data: [doc] } }),
  useDeleteDocument: () => ({}),
}))
vi.mock('html2pdf.js', () => ({
  default: () => {
    throw new Error('canvas failed')
  },
}))

let view
beforeEach(async () => {
  view = await render(<DocumentGenerator jobHash="job-1" />)
  await click(view.container.querySelector('li button'))
})
afterEach(() => view?.unmount())

it('keeps its own markup classes in the preview', () => {
  // El saneado por defecto quita `class` (R-29); aquí el marcado es nuestro.
  expect(view.container.querySelector('h1').className).toContain('font-semibold')
})

it('says so when the PDF cannot be generated (R-29)', async () => {
  await click(buttonByText(view.container, 'Download PDF'))
  await waitFor(() =>
    [...view.container.querySelectorAll('[role="alert"]')].some((n) =>
      n.textContent.includes('canvas failed'),
    ),
  )
})
