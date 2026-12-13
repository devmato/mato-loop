import { ref, watch } from 'vue'

// Only the previous and current selection owners need to react, even in a long diff or chat.
const targets = new Map()
let owner, listeners, pointer = null

function ownerOf(node) {
  for (; node; node = node.parentNode) if (targets.has(node)) return targets.get(node)
}

function listen() {
  listeners = new AbortController()
  const options = { signal: listeners.signal }
  document.addEventListener('selectionchange', () => {
    const selection = document.getSelection()
    const next = ownerOf(selection?.anchorNode) || ownerOf(selection?.focusNode)
    if (next && owner !== next) owner?.clear()
    owner = next || owner
    owner?.settle()
  }, options)
  document.addEventListener('pointerdown', event => {
    if (event.button !== 0 || event.target.closest?.('.chat-quote-selection__button')) return
    owner?.clear()
    owner = ownerOf(event.target)
    pointer = event.pointerType === 'touch' ? null : event.pointerId
    if (owner) owner.touch.value = event.pointerType === 'touch'
  }, { ...options, capture: true })
  function release(event) {
    if (pointer === null || (event.type !== 'blur' && event.pointerId !== pointer)) return
    pointer = null
    owner?.settle()
  }
  document.addEventListener('pointerup', release, { ...options, capture: true })
  document.addEventListener('pointercancel', release, { ...options, capture: true })
  window.addEventListener('blur', release, options)
  document.addEventListener('scroll', () => owner?.reposition(), { ...options, capture: true })
  window.addEventListener('resize', () => owner?.reposition(), options)
}

export function useSelectionAction({ target, open, hide, update, reposition, delay }) {
  const touch = ref(false)
  let timer, held
  function clear() {
    clearTimeout(timer)
    timer = held = undefined
    if (!open.value) hide()
  }
  function settle() {
    if (open.value || held) return
    clearTimeout(timer)
    if (!touch.value) hide()
    if (pointer !== null) return
    timer = setTimeout(() => { timer = undefined; update() }, delay)
  }
  const action = { clear, settle, touch, reposition: () => { if (!open.value) reposition() } }
  watch(target, (node, _, cleanup) => {
    if (!node) return
    if (!targets.size) listen()
    targets.set(node, action)
    cleanup(() => {
      clear()
      targets.delete(node)
      if (owner === action) owner = null
      if (!targets.size) { listeners.abort(); pointer = null }
    })
  }, { immediate: true })
  // An open popover stays anchored even when focus moves into its input.
  watch(open, (active, _, cleanup) => {
    if (!active) return
    const controller = new AbortController()
    document.addEventListener('scroll', reposition, { signal: controller.signal, capture: true })
    window.addEventListener('resize', reposition, { signal: controller.signal })
    cleanup(() => controller.abort())
  })
  function hold(event, snapshot) {
    if (event.pointerType !== 'touch') return
    clearTimeout(timer)
    timer = undefined
    held = snapshot()
  }
  function take() {
    const value = held
    held = undefined
    return value
  }
  return { touch, settle, clear, hold, take, busy: () => pointer !== null || timer !== undefined || held }
}
