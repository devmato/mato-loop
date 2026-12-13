import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { positionedSessionCandidate, reportPositionedSession } from 'src/utils/performance-diagnostics'
import { mergeMessages } from './model'
import {
  chatBottomDistance,
  chatHistoryNearTop,
  chatReadingAnchor,
  chatReadingOffset,
  chatScrollKey,
  chatScrollTouch,
  chatScrollWheel,
  chatShouldFollowBottom,
  scrollChatToBottom
} from './scroll'

// Keep interactive prepends smaller than the rendered slice so the current
// message stays mounted while Quasar updates its range.
const SCROLL_HISTORY_PAGE_SIZE = 8
const HISTORY_PROGRESS_DELAY = 250
const STORED_MESSAGE_ID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i

export function useChatViewport({
  chat, tabs, routeSessionId, routeMessageId, active, messageSize, historyPaused,
  scrollArea, scrollContent, virtualScroll, displayMessages, historyWindow, setWorkHistoryExpanded
}) {
  const followingBottom = ref(true)
  const transcriptPreparing = ref(Boolean(chat.current))
  const positionLoadFailed = ref(false)
  const showScrollToBottom = computed(() => positionLoadFailed.value || !transcriptPreparing.value && !followingBottom.value)
  const showHistoryProgress = ref(false)
  const highlightedMessageId = ref(null)
  let target, observer, operation, scheduledFrame, userScrollTimer, highlightTimer
  let diagnosticsFrame
  let disposed = false
  let resetSizes = false
  let revealMessageId = null
  let readingAnchor = null
  // null: idle, 0: scrollbar drag, +/-1: directed input.
  let gesture = null
  let touchStartY = null
  let lastScrollTop = 0
  const failedHistoryCursors = ref({})
  const historyCursor = computed(() => historyWindow.value ? historyWindow.value.nextCursor : chat.current?.nextMessageCursor)
  const olderHistoryFailed = computed(() => Boolean(historyCursor.value)
    && (historyCursor.value === failedHistoryCursors.value.nextCursor || !historyWindow.value && chat.olderMessagesLoadFailed))
  const newerHistoryFailed = computed(() => Boolean(historyWindow.value?.newerCursor)
    && historyWindow.value.newerCursor === failedHistoryCursors.value.newerCursor)
  let historyRequest = null
  let historyProgressTimer
  let positionSessionId = chat.current?.id || null

  function savePosition() {
    if (tabs?.items.some(tab => tab.key === positionSessionId) && !transcriptPreparing.value) {
      const anchor = !followingBottom.value && (operation ? readingAnchor : captureAnchor() || readingAnchor)
      if (anchor) tabs.readingPositions[positionSessionId] = anchor
      else delete tabs.readingPositions[positionSessionId]
    }
  }
  watch(routeSessionId, savePosition, { flush: 'sync' })

  const elements = () => [...(scrollContent.value?.querySelectorAll('[data-message-id]') || [])]
  const findElement = id => elements().find(element => element.dataset.messageId === id || element.dataset.renderId === id)
  const captureAnchor = () => chatReadingAnchor(target, elements())
  const rowId = message => message.renderId || message.id
  function findAnchorIndex(anchor) {
    if (!anchor) return -1
    const index = displayMessages.value.findIndex(message => rowId(message) === anchor.id)
    return index >= 0 ? index : displayMessages.value.findIndex(message => message.id === anchor.messageId)
  }
  const matchesView = request => !disposed && active.value
    && virtualScroll.value === request.view && chat.current?.id === request.sessionId
    && routeSessionId.value === request.routeId
  const isCurrent = request => operation === request && matchesView(request)

  function cancelLayout() {
    clearTimeout(highlightTimer)
    highlightedMessageId.value = null
    if (scheduledFrame != null) window.cancelAnimationFrame(scheduledFrame)
    scheduledFrame = null
    operation?.controller?.abort()
    operation = null
  }

  async function rendered(request) {
    await nextTick()
    if (!isCurrent(request)) return false
    await new Promise(resolve => window.requestAnimationFrame(resolve))
    await nextTick()
    return isCurrent(request)
  }

  function scheduleTranscriptLayout() {
    if (disposed || !active.value || scheduledFrame != null) return
    scheduledFrame = window.requestAnimationFrame(() => {
      scheduledFrame = null
      layoutTranscript()
    })
  }

  async function loadUntil(findIndex, request) {
    let index = findIndex()
    while (index < 0 && isCurrent(request) && chat.current?.nextMessageCursor) {
      const cursor = chat.current.nextMessageCursor
      await chat.loadOlderMessages(request.sessionId)
      if (!isCurrent(request)) break
      index = findIndex()
      if (chat.current.nextMessageCursor === cursor) break
    }
    return index
  }

  async function jumpToMessageWindow(id, request) {
    // Local transcript rows (e.g. context summaries) have no stored message ID.
    if (!chat.fetchMessageWindow || !STORED_MESSAGE_ID.test(id)) return 'fallback'
    request.controller = new AbortController()
    const result = await chat.fetchMessageWindow(request.sessionId, id, request.controller.signal)
    if (!isCurrent(request) || !result) return 'missing'
    if (!result.items?.length) return 'fallback'
    transcriptPreparing.value = true
    historyWindow.value = chat.joinHistoryWindow(result) ? null : result
    failedHistoryCursors.value = {}
    resetSizes = true
    return result
  }

  function retryPositionLoad() {
    positionLoadFailed.value = false
    scheduleTranscriptLayout()
  }

  function alignPosition(element, anchor) {
    if (followingBottom.value) scrollChatToBottom(target)
    else {
      const offset = chatReadingOffset(target, element, anchor, transcriptPreparing.value)
      if (offset != null) target.scrollTop = offset
    }
    lastScrollTop = target?.scrollTop || 0
  }

  async function position(request, index, edge, anchor) {
    const message = displayMessages.value[index]
    const id = message ? rowId(message) : null
    if (id && (edge === 'center' || !findElement(id))) {
      request.view.scrollTo(index, `${edge}-force`)
      // Move with the new slice, not a frame later when Quasar has measured it.
      await nextTick()
      if (!isCurrent(request)) return false
      if (edge !== 'center') alignPosition(findElement(id), anchor)
      if (!await rendered(request)) return false
    }
    const element = id ? findElement(id) : null
    if (id && !element) return false
    const reference = edge === 'center' && element && target ? {
      offsetTop: Math.max(0, (target.clientHeight - element.getBoundingClientRect().height) / 2)
    } : anchor
    alignPosition(element, reference)
    return element || true
  }

  async function resolveMessageLink(messageId, request) {
    const matches = message => message.id === messageId || message.workHistory?.entries?.some(entry => (
      entry.message?.id === messageId || entry.batchId === messageId || entry.result?.id === messageId
    ))
    const find = () => displayMessages.value.findIndex(matches)
    if (find() >= 0) return find
    if (chat.loading || chat.transcriptUnverified) return null
    if (!historyCursor.value && !chat.current?.messages?.some(message => message.id === messageId)) return find
    const result = await jumpToMessageWindow(messageId, request)
    if (!isCurrent(request)) return null
    if (result === 'fallback') await loadUntil(find, request)
    else if (result !== 'missing' && find() < 0) {
      // A folded row may only be visible as its section's reply.
      const ids = new Set(result.items.map(message => message.id))
      const section = () => displayMessages.value.findLastIndex(message => message.role === 'assistant' && ids.has(message.id))
      if (section() >= 0) return section
      historyWindow.value = null
    }
    return find
  }

  function reportVisiblePosition(request, searchedMessage, element) {
    if (!tabs) return
    const deepLink = Boolean(routeMessageId.value)
    const action = positionedSessionCandidate(request.routeId, deepLink)
    if (!action || deepLink && !searchedMessage) return
    if (diagnosticsFrame != null) window.cancelAnimationFrame(diagnosticsFrame)
    // Vue removes the invisible/inert state before the next browser frame.
    // A visible positioned frame is a rendering opportunity, not a paint timestamp.
    diagnosticsFrame = window.requestAnimationFrame(() => {
      diagnosticsFrame = null
      if (!matchesView(request) || transcriptPreparing.value || positionLoadFailed.value
        || positionedSessionCandidate(routeSessionId.value, Boolean(routeMessageId.value)) !== action) return
      const row = element === true ? request.view.$el : element
      if (!target?.contains(row) || row.closest('[inert]') || window.getComputedStyle(row).visibility !== 'visible') return
      const viewport = target.getBoundingClientRect()
      const rect = row.getBoundingClientRect()
      const left = Math.max(0, viewport.left, rect.left)
      const top = Math.max(0, viewport.top, rect.top)
      const right = Math.min(window.innerWidth, viewport.right, rect.right)
      const bottom = Math.min(window.innerHeight, viewport.bottom, rect.bottom)
      if (left >= right || top >= bottom) return
      if (row.contains(document.elementFromPoint((left + right) / 2, (top + bottom) / 2))) reportPositionedSession(action)
    })
  }

  // Ordinary updates need only the mounted row. Do not ask Quasar to reset or
  // refresh the virtual list for every token, image or composer resize.
  function layoutTranscript(prepended = false) {
    if (scheduledFrame != null) window.cancelAnimationFrame(scheduledFrame)
    scheduledFrame = null
    const view = virtualScroll.value
    const sessionId = chat.current?.id
    const routeId = routeSessionId.value
    if (disposed || !active.value || !view || routeId && sessionId !== routeId || positionLoadFailed.value) return
    if (operation) {
      operation.pending = true
      return
    }
    if (!transcriptPreparing.value && !revealMessageId && !resetSizes) {
      // Only a prepend may compensate under the user's finger. Following the
      // live end, on the other hand, never waits for a gesture to settle.
      if (!followingBottom.value && gesture != null && !prepended) return
      const last = displayMessages.value.at(-1)
      const id = followingBottom.value ? last && rowId(last) : readingAnchor?.id
      const element = id && findElement(id)
      if (!id || element) {
        alignPosition(element, readingAnchor)
        maybeLoadOlderHistory()
        return
      }
    }
    if (revealMessageId && chat.olderMessagesLoading) return
    operation = { view, sessionId, routeId }
    void positionTranscript(operation, revealMessageId)
  }

  // Only navigation, a size reset or an off-screen target needs a cancellable
  // operation. A session switch invalidates it before another row can be shown.
  async function positionTranscript(request, messageId) {
    let findTarget, searchedMessage
    try {
      if (messageId) {
        try {
          findTarget = await resolveMessageLink(messageId, request)
        } catch {
          if (isCurrent(request)) positionLoadFailed.value = true
          return
        }
        if (!isCurrent(request) || !findTarget) return
        searchedMessage = displayMessages.value[findTarget()]
        if (searchedMessage) {
          setFollowMode(false, null)
          highlightedMessageId.value = searchedMessage.id
          if (searchedMessage.id !== messageId && searchedMessage.workHistory) {
            setWorkHistoryExpanded(searchedMessage.workHistory.id || searchedMessage.id, true)
          }
        }
      }
      if (resetSizes) {
        request.view.reset?.()
        resetSizes = false
      }
      if (transcriptPreparing.value && !await rendered(request)) return

      let element
      if (searchedMessage) element = await position(request, findTarget(), 'center')
      else if (!followingBottom.value) {
        const index = findAnchorIndex(readingAnchor)
        if (index >= 0) element = await position(request, index, 'start', readingAnchor)
        if (!isCurrent(request)) return
        // Never fetch another page just to restore a tab. If a live row was
        // removed, keep reading at the current position rather than jumping.
        if (!element && transcriptPreparing.value) setFollowMode(true)
        else if (!element) readingAnchor = captureAnchor()
      }
      if (followingBottom.value) element = await position(request, displayMessages.value.length - 1, 'end')
      if (!isCurrent(request) || !element) return
      transcriptPreparing.value = false
      if (searchedMessage) {
        // Focus only after Vue has removed inert.
        await nextTick()
        if (!isCurrent(request)) return
        element.focus?.({ preventScroll: true })
        clearTimeout(highlightTimer)
        highlightTimer = window.setTimeout(() => { highlightedMessageId.value = null }, 2500)
      }
      if (revealMessageId === messageId) revealMessageId = null
      if (!followingBottom.value) readingAnchor = captureAnchor() || readingAnchor
      reportVisiblePosition(request, searchedMessage, element)
      maybeLoadOlderHistory()
    } finally {
      if (isCurrent(request)) {
        operation = null
        if (request.pending) scheduleTranscriptLayout()
      }
    }
  }

  function maybeLoadOlderHistory() {
    // Fill the viewport and keep a screen of history ahead, including on open and restore.
    if (!transcriptPreparing.value && !revealMessageId
      && !positionLoadFailed.value && chatHistoryNearTop(target) && !olderHistoryFailed.value) {
      void loadHistory()
    }
  }

  function maybeLoadNewerHistory() {
    if (historyWindow.value?.newerCursor && !newerHistoryFailed.value && target?.clientHeight > 0
      && chatBottomDistance(target) <= target.clientHeight) void loadHistory(true)
  }

  function resetHistoryProgress() {
    clearTimeout(historyProgressTimer)
    showHistoryProgress.value = false
  }

  function resetHistoryPaging() {
    historyRequest?.controller?.abort()
    historyRequest = null
    failedHistoryCursors.value = {}
    resetHistoryProgress()
  }

  async function loadHistory(newer = false) {
    const currentWindow = historyWindow.value
    const cursorKey = newer ? 'newerCursor' : 'nextCursor'
    const cursor = newer ? currentWindow?.newerCursor : historyCursor.value
    const sessionId = chat.current?.id
    if (!cursor || !sessionId || sessionId !== routeSessionId.value || disposed || !active.value
      || historyPaused.value || chat.loading || newer && transcriptPreparing.value) return
    if (historyRequest) {
      // Remember the user's direction without paging in parallel or across windows.
      if (newer && !historyRequest.newer) historyRequest.loadNewerNext = true
      return
    }
    if (chat.olderMessagesLoading) return
    const request = {
      sessionId, newer,
      controller: currentWindow ? new AbortController() : null
    }
    historyRequest = request
    delete failedHistoryCursors.value[cursorKey]
    if (!newer) {
      clearTimeout(historyProgressTimer)
      if (!showHistoryProgress.value) {
        historyProgressTimer = window.setTimeout(() => { showHistoryProgress.value = true }, HISTORY_PROGRESS_DELAY)
      }
    }
    try {
      const pageSize = newer || !followingBottom.value ? SCROLL_HISTORY_PAGE_SIZE : undefined
      if (currentWindow) {
        const page = await chat.fetchMessagePage(sessionId, cursor, pageSize, request.controller.signal, newer)
        if (historyRequest !== request || historyWindow.value !== currentWindow || chat.current?.id !== sessionId) return
        if (page.nextCursor === cursor || newer && page.nextCursor && !page.items?.some(message => message.id === page.nextCursor)) {
          failedHistoryCursors.value[cursorKey] = cursor
          return
        }
        const [base, preferred] = newer ? [currentWindow, page] : [page, currentWindow]
        const window = {
          ...currentWindow,
          items: mergeMessages(base.items, preferred.items),
          contextSummaries: mergeMessages(base.contextSummaries, preferred.contextSummaries),
          [cursorKey]: page.nextCursor || null
        }
        historyWindow.value = newer && chat.joinHistoryWindow(window) ? null : window
      } else {
        await chat.loadOlderMessages(sessionId, pageSize)
        if (historyRequest === request && !historyPaused.value && historyCursor.value === cursor) {
          failedHistoryCursors.value[cursorKey] = cursor
        }
      }
    } catch {
      if (currentWindow && historyRequest === request) failedHistoryCursors.value[cursorKey] = cursor
    } finally {
      if (historyRequest === request) {
        historyRequest = null
        if (!newer) {
          if (olderHistoryFailed.value || !showHistoryProgress.value) resetHistoryProgress()
          else historyProgressTimer = window.setTimeout(resetHistoryProgress, HISTORY_PROGRESS_DELAY)
        }
        if (request.loadNewerNext) void loadHistory(true)
        else scheduleTranscriptLayout()
      }
    }
  }

  function handleVirtualScroll() {
    if (operation) return
    if (gesture != null && !followingBottom.value) {
      readingAnchor = captureAnchor() || readingAnchor
    }
    if (transcriptPreparing.value || revealMessageId) scheduleTranscriptLayout()
  }

  function beginActivityResize() {
    if (!chat.current || followingBottom.value) return
    cancelLayout()
    revealMessageId = null
    positionLoadFailed.value = false
    readingAnchor = captureAnchor() || readingAnchor
  }

  function setFollowMode(follow, anchor = null) {
    followingBottom.value = follow
    readingAnchor = follow ? null : anchor
    if (follow && tabs && positionSessionId) delete tabs.readingPositions[positionSessionId]
  }

  // Only user input changes the mode, never a measurement or a layout write.
  function applyMovement(direction) {
    if (direction < 0 && historyRequest) historyRequest.loadNewerNext = false
    const follow = !historyWindow.value && chatShouldFollowBottom(followingBottom.value, direction, chatBottomDistance(target))
    if (follow === followingBottom.value) return
    setFollowMode(follow, follow ? null : captureAnchor())
    if (follow) scheduleTranscriptLayout()
  }

  function handleScroll() {
    const movement = Math.sign(target.scrollTop - lastScrollTop)
    lastScrollTop = target.scrollTop
    if (!active.value || gesture == null || operation || !movement) return
    if (!gesture || movement === gesture) applyMovement(movement)
    const anchor = !followingBottom.value && captureAnchor()
    if (anchor) readingAnchor = anchor
    if (movement > 0) maybeLoadNewerHistory()
    else if (!anchor && target.scrollTop <= 0 && displayMessages.value.length) {
      // Bring the loaded slice into view after a large jump.
      virtualScroll.value?.scrollTo(0, 'start')
    }
    maybeLoadOlderHistory()
    if (touchStartY == null && gesture) scheduleUserScrollEnd()
  }

  function beginUserScroll(direction) {
    cancelLayout()
    revealMessageId = null
    positionLoadFailed.value = false
    gesture = direction
    clearTimeout(userScrollTimer)
  }

  function scheduleUserScrollEnd() {
    clearTimeout(userScrollTimer)
    userScrollTimer = window.setTimeout(() => {
      gesture = null
      // Momentum scrolling can continue after touchend; capture only when it settles.
      if (!transcriptPreparing.value && !followingBottom.value) readingAnchor = captureAnchor() || readingAnchor
    }, 180)
  }

  function scrollGesture(direction, event) {
    if (!direction || !active.value || transcriptPreparing.value || !target) return
    if (direction > 0 && followingBottom.value && !revealMessageId) return
    // Let nested scroll areas (e.g. terminal output) consume their own input.
    for (let node = event.target; node && node !== target && target.contains(node); node = node.parentElement) {
      if (node.scrollHeight > node.clientHeight && /auto|scroll/.test(getComputedStyle(node).overflowY)
        && (direction < 0 ? node.scrollTop > 0 : chatBottomDistance(node) > 1)) return
    }
    if (direction < 0 && target.scrollTop <= 0 && !historyCursor.value) return
    beginUserScroll(direction)
    applyMovement(direction)
    // A gesture at the edge of a history window may not emit a scroll event.
    if (direction < 0) maybeLoadOlderHistory()
    else maybeLoadNewerHistory()
    if (touchStartY == null) scheduleUserScrollEnd()
  }

  function handleTouchStart(event) {
    if (transcriptPreparing.value) return
    touchStartY = event.touches?.[0]?.clientY ?? null
  }
  function handleTouchMove(event) {
    const direction = chatScrollTouch(event, touchStartY)
    if (!direction) return
    touchStartY = event.touches[0].clientY
    scrollGesture(direction, event)
  }
  function handleTouchEnd() {
    touchStartY = null
    if (gesture != null) scheduleUserScrollEnd()
  }
  function handleScrollAreaMouseDown(event) {
    if (transcriptPreparing.value || event.button !== 0 || !target || target.contains(event.target)) return
    beginUserScroll(0)
    window.removeEventListener('mouseup', scheduleUserScrollEnd)
    window.addEventListener('mouseup', scheduleUserScrollEnd, { once: true })
  }

  function stopUserScroll() {
    gesture = null
    touchStartY = null
    clearTimeout(userScrollTimer)
    window.removeEventListener('mouseup', scheduleUserScrollEnd)
  }

  function enableFollowMode() {
    cancelLayout()
    revealMessageId = null
    positionLoadFailed.value = false
    stopUserScroll()
    setFollowMode(true)
    if (historyWindow.value) {
      resetHistoryPaging()
      transcriptPreparing.value = true
      historyWindow.value = null
      resetSizes = true
    }
    scheduleTranscriptLayout()
  }

  watch(() => tabs?.followLatestRequest, request => {
    if (request && request.sessionId === routeSessionId.value && request.sessionId === chat.current?.id) {
      enableFollowMode()
    }
  })

  watch([() => chat.current?.id, routeSessionId, routeMessageId], ([sessionId], previous = []) => {
    cancelLayout()
    positionLoadFailed.value = false
    failedHistoryCursors.value = {}
    revealMessageId = routeMessageId.value
    const switched = sessionId !== previous[0] || routeSessionId.value !== previous[1]
    if (switched || historyWindow.value) {
      historyWindow.value = null
      resetHistoryPaging()
      if (switched) {
        positionSessionId = sessionId || null
        stopUserScroll()
      }
      const anchor = switched ? tabs?.readingPositions[sessionId] : null
      setFollowMode(!anchor, anchor)
      transcriptPreparing.value = Boolean(sessionId)
      resetSizes = true
    }
    scheduleTranscriptLayout()
  }, { immediate: true, flush: 'sync' })

  watch([displayMessages, () => chat.current], ([rows, session], [previous, oldSession]) => {
    const reconciled = !historyWindow.value && session && session !== oldSession && session.id === oldSession?.id && !chat.loading
    if (reconciled && transcriptPreparing.value) cancelLayout()
    // Sample the old DOM once, immediately before Vue replaces or prepends rows.
    const prepended = historyRequest && !historyRequest.newer && rows[0]?.id !== previous[0]?.id
    if ((prepended || reconciled) && active.value && !transcriptPreparing.value && !revealMessageId) {
      if (!followingBottom.value) readingAnchor = captureAnchor() || readingAnchor
      nextTick(() => layoutTranscript(prepended))
    } else {
      scheduleTranscriptLayout()
    }
  }, { flush: 'pre' })
  watch(() => chat.loading, loading => {
    if (loading) cancelLayout()
    else scheduleTranscriptLayout()
  }, { flush: 'sync' })
  watch([historyPaused, () => chat.olderMessagesLoading], ([paused, loading]) => {
    if (!paused && !loading) scheduleTranscriptLayout()
  })
  watch(messageSize, () => {
    resetSizes = true
    scheduleTranscriptLayout()
  })
  watch(active, shown => {
    if (shown) {
      scheduleTranscriptLayout()
    } else {
      // Preserve the last visible row before pausing the viewport.
      if (historyRequest) historyRequest.loadNewerNext = false
      if (!followingBottom.value && !transcriptPreparing.value && !operation) {
        readingAnchor = captureAnchor() || readingAnchor
      }
      cancelLayout()
      stopUserScroll()
    }
  }, { flush: 'sync' })
  watch(virtualScroll, () => {
    cancelLayout()
    scheduleTranscriptLayout()
  }, { flush: 'post' })

  const listeners = {
    scroll: handleScroll, touchstart: handleTouchStart, touchmove: handleTouchMove,
    touchend: handleTouchEnd, touchcancel: handleTouchEnd, wheel: event => scrollGesture(chatScrollWheel(event), event)
  }
  onMounted(() => {
    target = scrollArea.value?.getScrollTarget?.() || null
    lastScrollTop = target?.scrollTop || 0
    for (const [event, listener] of Object.entries(listeners)) target?.addEventListener(event, listener, { passive: true })
    if (typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(() => layoutTranscript())
      if (scrollContent.value) observer.observe(scrollContent.value)
      if (target) observer.observe(target)
    }
    scheduleTranscriptLayout()
  })
  onBeforeUnmount(() => {
    savePosition()
    disposed = true
    if (diagnosticsFrame != null) window.cancelAnimationFrame(diagnosticsFrame)
    cancelLayout()
    resetHistoryPaging()
    stopUserScroll()
    observer?.disconnect()
    for (const [event, listener] of Object.entries(listeners)) target?.removeEventListener(event, listener)
  })

  return {
    followingBottom, transcriptPreparing, highlightedMessageId, positionLoadFailed, retryPositionLoad,
    scheduleTranscriptLayout, loadHistory, olderHistoryFailed, newerHistoryFailed,
    showHistoryProgress, showScrollToBottom, enableFollowMode,
    beginActivityResize, handleVirtualScroll,
    handleScrollKey: event => scrollGesture(chatScrollKey(event), event), handleScrollAreaMouseDown,
    scrollToTop: () => { if (target) target.scrollTop = 0 }
  }
}
