import { beforeEach, describe, expect, it, vi } from 'vitest'
import {
  clearEmployeeKioskPin,
  getKioskMyWeek,
  getKioskRoster,
  postPunch,
  setEmployeeKioskPin,
} from './client'

beforeEach(() => vi.restoreAllMocks())

describe('kiosk api', () => {
  it('sends the device token, NOT an OIDC bearer', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify([]), { status: 200 }),
    )
    await getKioskRoster('dev-tok')
    const [url, init] = fetchMock.mock.calls[0]!
    expect(url).toBe('/api/kiosk/employees')
    const headers = new Headers(init!.headers)
    expect(headers.get('X-Kiosk-Token')).toBe('dev-tok')
    expect(headers.get('Authorization')).toBeNull()
  })

  it('posts a punch as multipart with the photo', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ punch_id: 1 }), { status: 201 }),
    )
    const blob = new Blob([new Uint8Array([1, 2, 3])], { type: 'image/jpeg' })
    await postPunch('dev-tok', 7, 'clock_in', blob)
    const [url, init] = fetchMock.mock.calls[0]!
    expect(url).toBe('/api/kiosk/punch')
    expect(init!.method).toBe('POST')
    const body = init!.body as FormData
    expect(body.get('employee_id')).toBe('7')
    expect(body.get('punch_type')).toBe('clock_in')
    expect(body.get('photo')).toBeInstanceOf(Blob)
    expect(new Headers(init!.headers).get('X-Kiosk-Token')).toBe('dev-tok')
  })

  it('fetches my-week with the device token and both REQUIRED params', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(
        JSON.stringify({ employee_id: 7, week_start: '2026-07-20', published: true, shifts: [] }),
        { status: 200 },
      ),
    )
    await getKioskMyWeek('dev-tok', 7, '2026-07-20')
    const [url, init] = fetchMock.mock.calls[0]!
    expect(url).toBe('/api/kiosk/my-week?employee_id=7&week_start=2026-07-20')
    const headers = new Headers(init!.headers)
    expect(headers.get('X-Kiosk-Token')).toBe('dev-tok')
    expect(headers.get('Authorization')).toBeNull()
  })

  it('posts a photo-free PIN punch without attaching a photo field', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ punch_id: 2 }), { status: 201 }),
    )
    await postPunch('dev-tok', 7, 'clock_in', null, '1234')
    const [url, init] = fetchMock.mock.calls[0]!
    expect(url).toBe('/api/kiosk/punch')
    expect(init!.method).toBe('POST')
    const body = init!.body as FormData
    expect(body.get('employee_id')).toBe('7')
    expect(body.get('punch_type')).toBe('clock_in')
    expect(body.get('photo')).toBeNull()
    expect(body.get('pin')).toBe('1234')
  })

  it('sets and clears an employee kiosk PIN', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ employee_id: 7, has_kiosk_pin: true }), { status: 200 }),
      )
      .mockResolvedValueOnce(new Response(null, { status: 204 }))

    const res = await setEmployeeKioskPin(7, '4321')
    expect(res).toEqual({ employee_id: 7, has_kiosk_pin: true })
    expect(fetchMock.mock.calls[0]![0]).toBe('/api/employees/7/kiosk-pin')
    expect(fetchMock.mock.calls[0]![1]!.method).toBe('PUT')
    expect(fetchMock.mock.calls[0]![1]!.body).toBe(JSON.stringify({ pin: '4321' }))

    await clearEmployeeKioskPin(7)
    expect(fetchMock.mock.calls[1]![0]).toBe('/api/employees/7/kiosk-pin')
    expect(fetchMock.mock.calls[1]![1]!.method).toBe('DELETE')
  })
})
