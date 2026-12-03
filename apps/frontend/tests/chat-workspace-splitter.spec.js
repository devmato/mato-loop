// @vitest-environment jsdom
import { createApp, h, nextTick, ref } from 'vue'
import { expect, it, vi } from 'vitest'
import ChatWorkspaceSplitter from '../src/features/chat/components/ChatWorkspaceSplitter.vue'

it.each([
  { title: 'keeps the handle in place on release from maximized view', startMaximized: true, start: 8, moves: [100], expected: [['25', false], ['25', false]] },
  { title: 'previews collapse beyond the tolerance area and commits only on release', startMaximized: false, start: 608, moves: [196, 192, 204, 192], expected: [['25', false], ['25', true], ['25', false], ['25', true], ['0', false]] }
])('$title', async ({ startMaximized, start, moves, expected }) => {
  const maximized = ref(startMaximized)
  const splitRatio = ref(60)
  const root = document.createElement('div')
  document.body.append(root)
  const app = createApp(() => h(ChatWorkspaceSplitter, {
    open: true,
    maximized: maximized.value,
    splitRatio: splitRatio.value,
    'onUpdate:maximized': value => { maximized.value = value },
    'onUpdate:splitRatio': value => { splitRatio.value = value }
  }))
  app.component('QIcon', { render: () => null })
  app.mount(root)
  try {
    root.firstElementChild.getBoundingClientRect = () => ({ width: 1000 })
    const handle = root.querySelector('[role="separator"]')
    handle.setPointerCapture = vi.fn()
    const snapshot = () => [handle.getAttribute('aria-valuenow'), root.firstElementChild.classList.contains('chat-workspace-splitter--snap-preview')]
    const pointer = (type, clientX) => {
      const event = new MouseEvent(type, { clientX })
      handle.dispatchEvent(Object.assign(event, { pointerId: 1, isPrimary: true }))
    }
    const states = []
    pointer('pointerdown', start)
    for (const clientX of moves) {
      pointer('pointermove', clientX)
      await nextTick()
      states.push(snapshot())
    }
    pointer('pointerup', moves.at(-1))
    await nextTick()
    expect([...states, snapshot()]).toEqual(expected)
  } finally {
    app.unmount()
    root.remove()
  }
})
