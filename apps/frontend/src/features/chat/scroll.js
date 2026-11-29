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

export function chatShouldFollowBottom(following, userScrolledUp, userReachedBottom) {
  if (userReachedBottom) return true
  if (userScrolledUp) return false
  return following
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

export function restoreChatReadingAnchor(target, element, anchor) {
  if (!target || !element || !anchor) return
  const viewportTop = target.getBoundingClientRect().top
  target.scrollTop += element.getBoundingClientRect().top - viewportTop - anchor.offsetTop
}

export function chatHistoryNearTop(target) {
  return target?.clientHeight > 0 && target.scrollTop <= target.clientHeight
}

export function chatHistoryBottomSpace(target, content) {
  // Keep a short preview at the same offset when older rows are inserted above it.
  if (!target || !content || target.scrollHeight > target.clientHeight) return 0
  return Math.max(0, target.clientHeight - content.getBoundingClientRect().height)
}

export function chatScrollWheel(event) {
  return event.ctrlKey ? 0 : Math.sign(event.deltaY)
}

export function chatScrollKey(event) {
  if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey
    || event.target?.closest?.('input, textarea, select, [contenteditable="true"]')) return 0
  if (event.key === ' ') return event.shiftKey ? -1 : 1
  if (['ArrowUp', 'PageUp', 'Home'].includes(event.key)) return -1
  return ['ArrowDown', 'PageDown', 'End'].includes(event.key) ? 1 : 0
}

export function chatTouchTowardHistory(event, startY) {
  return startY != null && event.touches?.[0]?.clientY - startY > 8
}
