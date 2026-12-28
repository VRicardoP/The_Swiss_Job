import { afterEach, describe, expect, it, vi } from 'vitest'
import { analyticsApi, jobsApi, matchApi } from './api'
import useAuthStore from '../stores/authStore'

afterEach(() => vi.unstubAllGlobals())

describe('Exclusion API responses', () => {
  it('accepts a successful DELETE with no JSON body', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(null, { status: 204 })))
    await expect(analyticsApi.deleteFilter('test')).resolves.toBeUndefined()
  })

  it('preserves pending status on reads', async () => {
    const payload = { data: [], sync_status: { pending: true, version: 2 } }
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(payload)))
    await expect(analyticsApi.listFilters()).resolves.toEqual(payload)
  })

  it('does not swallow a failed deletion', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json({ detail: 'offline' }, { status: 503 })))
    await expect(analyticsApi.deleteFilter('test')).rejects.toMatchObject({ status: 503 })
  })
})


describe('Match facets API', () => {
  it('requests a bounded category page without title translation', async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      Response.json({ data: [], total: 0, weights_used: {} }),
    )
    vi.stubGlobal('fetch', fetchMock)

    await matchApi.getResults({
      limit: 50,
      offset: 100,
      category: 'H',
      translate: false,
    })

    expect(fetchMock).toHaveBeenCalledOnce()
    expect(fetchMock.mock.calls[0][0]).toBe(
      '/api/v1/match/results?limit=50&offset=100&category=H&translate=false',
    )
  })
})

// R-01: el BFF exige sesión en todo `/jobs` y el cliente pedía sin token. Se
// prueba a la altura del `fetch` porque simular `jobsApi` lo ocultaba.
describe('Catalogue requests carry the session', () => {
  afterEach(() => useAuthStore.getState().logout())

  it.each([
    ['search', () => jobsApi.search({ q: 'lehrer' }), '/api/v1/jobs/search?q=lehrer'],
    ['getJob', () => jobsApi.getJob('abc'), '/api/v1/jobs/abc'],
  ])('%s sends the bearer token', async (_name, call, url) => {
    useAuthStore.getState().setAuth('tok', 'rt', { id: 'u1' })
    const fetchMock = vi.fn().mockResolvedValue(Response.json({ data: [] }))
    vi.stubGlobal('fetch', fetchMock)

    await call()

    expect(fetchMock.mock.calls[0][0]).toBe(url)
    expect(fetchMock.mock.calls[0][1].headers.Authorization).toBe('Bearer tok')
  })
})
