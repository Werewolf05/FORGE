import { afterEach, describe, expect, it, vi } from 'vitest'
import { api, setApiToken } from './api'

describe('API authentication', () => {
  afterEach(() => {
    setApiToken('')
    vi.unstubAllGlobals()
  })

  it('sends the configured bearer token without persisting it', async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ provider_id: 'test' }), { status: 200 }),
    )
    vi.stubGlobal('fetch', fetchMock)
    setApiToken('temporary-test-token')

    await api.taskProvider()

    const options = fetchMock.mock.calls[0][1] as RequestInit
    expect(new Headers(options.headers).get('Authorization')).toBe('Bearer temporary-test-token')
  })
})
