// @vitest-environment jsdom
import { createApp, nextTick } from 'vue'
import { Notify, Quasar } from 'quasar'
import { expect, it, vi } from 'vitest'
import config from '../quasar.config'
import { enableToastSwipe } from '../src/app/toast-swipe'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))

function pointer(target, phase, x, y, pointerType = 'touch') {
  target.dispatchEvent(Object.assign(new MouseEvent(`pointer${phase}`, { bubbles: true, clientX: x, clientY: y }), {
    pointerType, pointerId: 1, isPrimary: true
  }))
}

it('dismisses only the swiped toast in either direction and leaves scrolling, mouse drags and the close button alone', async () => {
  const root = document.body.appendChild(document.createElement('div'))
  const app = createApp({ render: () => null })
  app.use(Quasar, { config: { notify: config().framework.config.notify }, plugins: { Notify } }).mount(root)
  const host = document.getElementById('q-notify')
  const stop = enableToastSwipe(host)
  const dismissed = vi.fn()
  const close = ['First', 'Second', 'Third'].map(message => Notify.create({
    message, timeout: 0, onDismiss: () => dismissed(message)
  }))

  try {
    await nextTick()
    const [first, second, third] = host.querySelectorAll('.q-notification__message')
    pointer(first, 'down', 80, 20)
    pointer(first, 'up', 155, 22)
    pointer(second, 'down', 100, 20)
    pointer(second, 'up', 20, 25)

    pointer(third, 'down', 10, 10)
    pointer(third, 'move', 12, 50)
    pointer(third, 'up', 90, 50)
    pointer(third, 'down', 10, 10)
    pointer(third, 'up', 40, 10)
    pointer(third, 'down', 10, 10, 'mouse')
    pointer(third, 'up', 90, 10, 'mouse')
    expect(dismissed.mock.calls).toEqual([['First'], ['Second']])

    third.closest('.q-notification').querySelector('[aria-label="Meldung schließen"]').click()
    expect(dismissed).toHaveBeenLastCalledWith('Third')
  } finally {
    close.forEach(dismiss => dismiss())
    await nextTick()
    stop()
    host.remove()
    app.unmount()
    root.remove()
  }
})
