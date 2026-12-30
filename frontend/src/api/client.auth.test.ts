import { describe, expect, it, vi, beforeEach } from 'vitest'
import * as oidc from '../auth/oidc'
import { getAuthorizeUrl, getProperties } from './client'

beforeEach(() => vi.restoreAllMocks())

describe('getAuthorizeUrl', () => {
  it('omits provider query param when provider is omitted or qbo, and includes it for xero', async () => {
    vi.spyOn(oidc, 'getAccessToken').mockResolvedValue('tok-xyz')
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(
      () =>
        Promise.resolve(
          new Response(JSON.stringify({ url: 'https://oauth.test/authorize' }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        ),
    )

    await getAuthorizeUrl()
    await getAuthorizeUrl('qbo')
    await getAuthorizeUrl('xero')

    expect(fetchMock.mock.calls[0]![0]).toBe('/api/integrations/accounting/authorize')
    expect(fetchMock.mock.calls[1]![0]).toBe('/api/integrations/accounting/authorize')
    expect(fetchMock.mock.calls[2]![0]).toBe('/api/integrations/accounting/authorize?provider=xero')
  })
})

describe('API bearer injection', () => {
  it('attaches Authorization from the current access token', async () => {
    vi.spyOn(oidc, 'getAccessToken').mockResolvedValue('tok-xyz')
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify([]), { status: 200 }),
    )
    await getProperties()
    const init = fetchMock.mock.calls[0]![1] as RequestInit
    expect(new Headers(init.headers).get('Authorization')).toBe('Bearer tok-xyz')
  })

  it('redirects to login on 401', async () => {
    vi.spyOn(oidc, 'getAccessToken').mockResolvedValue('stale')
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('', { status: 401 }))
    const loginSpy = vi.spyOn(oidc, 'login').mockResolvedValue()
    await expect(getProperties()).rejects.toBeTruthy()
    expect(loginSpy).toHaveBeenCalled()
  })
})
