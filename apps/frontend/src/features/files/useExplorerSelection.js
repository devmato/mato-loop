import { computed, onBeforeUnmount, ref, watch } from 'vue'

export function useExplorerSelection(entries, focusPath, activate, showMenu) {
  const selection = ref(new Set())
  const multiSelect = ref(false)
  const touch = ref(false)
  const selected = computed(() => entries.value.filter(entry => selection.value.has(entry.path)))
  let anchor, press, timer, held

  function clearSelection() {
    multiSelect.value = false
    selection.value.clear()
    anchor = null
  }
  function select(entry, event = {}) {
    const items = entries.value
    const start = items.findIndex(item => item.path === anchor)
    if (event.shiftKey && start >= 0) {
      const end = items.indexOf(entry)
      selection.value = new Set(items.slice(Math.min(start, end), Math.max(start, end) + 1).map(item => item.path))
    } else {
      if (!event.ctrlKey && !event.metaKey) selection.value.clear()
      if (!selection.value.delete(entry.path)) selection.value.add(entry.path)
      anchor = entry.path
    }
    focusPath.value = entry.path
  }
  watch(entries, items => {
    const visible = new Set(items.map(item => item.path))
    for (const path of selection.value) if (!visible.has(path)) selection.value.delete(path)
  })
  function startPress(event, entry) {
    endPress()
    held = false
    if (event.pointerType !== 'touch') return
    press = event
    timer = setTimeout(() => {
      held = true
      showMenu(event, entry)
    }, 500)
  }
  function movePress(event) {
    if (press && Math.hypot(event.clientX - press.clientX, event.clientY - press.clientY) > 10) endPress()
  }
  function endPress() {
    clearTimeout(timer)
    press = null
  }
  onBeforeUnmount(endPress)
  function clickEntry(entry, event) {
    if (held) return
    if (touch.value && !multiSelect.value) {
      clearSelection()
      return activate(entry)
    }
    select(entry, multiSelect.value && !event.shiftKey ? { ctrlKey: true } : event)
    event.currentTarget.focus()
  }
  function doubleClick(entry, event) {
    if (!touch.value && !multiSelect.value && !event.ctrlKey && !event.metaKey && !event.shiftKey) activate(entry)
  }
  return { selection, selected, multiSelect, touch, clearSelection, select, clickEntry, doubleClick, startPress, movePress, endPress }
}
