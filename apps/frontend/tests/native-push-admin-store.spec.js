import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, expect, it, vi } from 'vitest'
import { useNativePushAdminStore } from '../src/features/notifications/native-push-admin-store'

const { api } = vi.hoisted(() => ({ api: { get: vi.fn(), post: vi.fn() } }))
vi.mock('src/boot/axios', () => ({ api }))

beforeEach(() => {
  setActivePinia(createPinia())
  vi.resetAllMocks()
})

it('tests only with a registered device and reloads the status afterward', async () => {
  const store = useNativePushAdminStore()
  const status = { enabled: true, configured: true, registeredDevices: 0 }
  api.get.mockResolvedValueOnce({ data: status })
    .mockResolvedValueOnce({ data: { ...status, registeredDevices: 2 } })
    .mockResolvedValueOnce({ data: { ...status, registeredDevices: 1 } })
  api.post.mockResolvedValue({ data: { attempted: 2, accepted: 1 } })

  await store.load()
  expect(await store.sendTest()).toBeNull()
  expect(api.post).not.toHaveBeenCalled()
  await store.load()
  expect(await store.sendTest()).toEqual({ attempted: 2, accepted: 1 })
  expect(api.post).toHaveBeenCalledWith('/notifications/native-push/test')
  expect(api.get).toHaveBeenLastCalledWith('/notifications/native-push/status')
  expect(store.status.registeredDevices).toBe(1)
})
