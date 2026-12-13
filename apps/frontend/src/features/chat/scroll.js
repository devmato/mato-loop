export function chatBottomDistance(target) {
  if (!target) return 0
  return Math.max(0, target.scrollHeight - target.clientHeight - target.scrollTop)
}

export function chatBottomOffset(target) {
  if (!target) return 0
  return Math.max(0, target.scrollHeight - target.clientHeight)
}

export function scrollChatToBottom(target) {
  if (!target) return
  target.scrollTop = chatBottomOffset(target)
}

export function chatShouldFollowBottom(following, direction, distance) {
  // scrollTop can be fractional even though the two heights are rounded.
  if (direction < 0) return false
  return following || (direction > 0 && distance <= 1)
}

export function chatReadingAnchor(target, elements = []) {
  const viewport = target?.getBoundingClientRect?.()
  if (!viewport) return null
  for (const element of elements) {
    const bounds = element.getBoundingClientRect()
    if (bounds.bottom <= viewport.top || bounds.top >= viewport.bottom) continue
    const id = element.dataset?.renderId || element.dataset?.messageId
    if (id) return { id, messageId: element.dataset.messageId || id, offsetTop: bounds.top - viewport.top }
  }
  return null
}

export function chatReadingOffset(target, element, anchor, reopening = false) {
  if (!target || !element || !anchor) return null
  const viewportTop = target.getBoundingClientRect().top
  const { top, bottom } = element.getBoundingClientRect()
  const height = bottom - top
  // On reopen, do not restore an offset showing only a row's footer. While
  // reading, retain even a small visible portion instead of jumping to the top.
  const minVisible = Math.min(height, target.clientHeight, reopening ? 48 : 1)
  const offsetTop = height > 0 && target.clientHeight > 0
    && (anchor.offsetTop + height < minVisible || anchor.offsetTop > target.clientHeight - minVisible)
    ? 0 : anchor.offsetTop
  return target.scrollTop + top - viewportTop - offsetTop
}

export function chatHistoryNearTop(target) {
  return target?.clientHeight > 0 && target.scrollTop <= target.clientHeight
}

export function chatScrollWheel(event) {
  return event.ctrlKey || event.defaultPrevented ? 0 : Math.sign(event.deltaY)
}

export function chatScrollKey(event) {
  if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey
    || event.target?.closest?.('input, textarea, select, [contenteditable="true"]')) return 0
  if (event.key === ' ') return event.shiftKey ? -1 : 1
  if (['ArrowUp', 'PageUp', 'Home'].includes(event.key)) return -1
  return ['ArrowDown', 'PageDown', 'End'].includes(event.key) ? 1 : 0
}

export function chatScrollTouch(event, startY) {
  if (startY == null || event.touches.length !== 1) return 0
  const delta = startY - event.touches[0].clientY
  return Math.abs(delta) > 8 ? Math.sign(delta) : 0
}
