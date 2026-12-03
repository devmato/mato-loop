import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { mergeMessages } from './model'
import {
  chatBottomDistance,
  chatBottomOffset,
  chatHistoryNearTop,
  chatReadingAnchor,
  chatReadingOffset,
  chatScrollKey,
  chatScrollWheel,
  chatShouldFollowBottom,
  chatTouchTowardHistory,
  scrollChatToBottom
} from './scroll'

// Keep interactive prepends smaller than the rendered slice so the current
// message stays mounted while Quasar updates its range.
const SCROLL_HISTORY_PAGE_SIZE = 8
const FOLLOW_DISTANCE = 64
const BOTTOM_TOLERANCE = 1
const HISTORY_PROGRESS_DELAY = 250
const STORED_MESSAGE_ID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i

export function useChatViewport({
  chat, tabs, routeSessionId, routeMessageId, active, messageSize, historyPaused,
  scrollArea, scrollContent, virtualScroll, displayMessages, historyWindow, setWorkHistoryExpanded
}) {
  const followingBottom = ref(true)
  const atBottom = ref(true)
  const transcriptPreparing = ref(Boolean(chat.current))
  const positionLoadFailed = ref(false)
  const showScrollToBottom = computed(() => !followingBottom.value && (positionLoadFailed.value
    || !transcriptPreparing.value && (Boolean(historyWindow.value) || !atBottom.value)))
  const showHistoryProgress = ref(false)
  const historyBottomSpace = ref(0)
  const highlightedMessageId = ref(null)
  let target, observer, operation, scheduledFrame, userScrollTimer, highlightTimer
  let disposed = false
  let pending = false
  let resetSizes = false
  let revealMessageId = null
  let readingAnchor = null
  let deferredReconciliation = null
  let restoreReconciledAnchor = false
  let userScrolling = false
  let touching = false
  let touchStartY = null
  let lastScrollTop = 0
  const failedHistoryCursors = ref({})
  const historyCursor = computed(() => historyWindow.value ? historyWindow.value.nextCursor : chat.current?.nextMessageCursor)
  const historyItems = computed(() => historyWindow.value?.items || chat.current?.messages || [])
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
  const isCurrent = request => !disposed && active.value && operation === request
    && virtualScroll.value === request.view && chat.current?.id === request.sessionId
    && routeSessionId.value === request.routeId

  function cancelLayout() {
    clearTimeout(highlightTimer)
    highlightedMessageId.value = null
    if (scheduledFrame != null) window.cancelAnimationFrame(scheduledFrame)
    scheduledFrame = null
    if (operation?.frame != null) window.cancelAnimationFrame(operation.frame)
    operation?.resume?.()
    operation?.controller?.abort()
    operation = null
  }

  async function rendered(request) {
    await nextTick()
    if (!isCurrent(request)) return false
    await new Promise(resolve => {
      request.resume = resolve
      request.frame = window.requestAnimationFrame(() => {
        request.frame = null
        request.resume = null
        resolve()
      })
    })
    await nextTick()
    return isCurrent(request)
  }

  function scheduleTranscriptLayout(reset = false) {
    if (disposed) return
    pending = true
    resetSizes ||= reset
    if (!active.value || userScrolling || operation || scheduledFrame != null) return
    scheduledFrame = window.requestAnimationFrame(() => {
      scheduledFrame = null
      void layoutTranscript()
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

  async function loadReadingAnchor(anchor, request) {
    const index = findAnchorIndex(anchor)
    if (index >= 0 || !anchor || !historyCursor.value) return index
    const windowResult = await jumpToMessageWindow(anchor.messageId, request)
    if (windowResult === 'missing' || !isCurrent(request)) return -1
    if (windowResult !== 'fallback') return findAnchorIndex(anchor)
    return loadUntil(() => findAnchorIndex(anchor), request)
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

  async function restoreReadingPosition(request, element, anchor, reserveSpace) {
    let offset = chatReadingOffset(target, element, anchor)
    if (offset == null) return true
    if (reserveSpace && offset > chatBottomOffset(target) + BOTTOM_TOLERANCE && scrollContent.value) {
      // Only reserve space if the measured layout cannot reach the reading anchor.
      const height = Math.min(scrollContent.value.getBoundingClientRect().height, target.scrollHeight)
      historyBottomSpace.value += Math.ceil(offset + target.clientHeight - height)
      await nextTick()
      if (!isCurrent(request)) return false
      offset = chatReadingOffset(target, element, anchor)
    }
    target.scrollTop = offset
    return true
  }

  async function position(request, index, edge, anchor, reserveSpace) {
    const id = index >= 0 ? rowId(displayMessages.value[index]) : null
    if (id && (edge === 'center' || reserveSpace || !findElement(id))) {
      request.view.scrollTo(index, `${edge}-force`)
      if (request.preserve) {
        // Compensate before paint, then correct against Quasar's measured slice.
        await nextTick()
        if (!isCurrent(request)) return false
        if (edge === 'end') scrollChatToBottom(target)
        else await restoreReadingPosition(request, findElement(id), anchor, false)
        if (!isCurrent(request)) return false
        lastScrollTop = target?.scrollTop || 0
      }
      if (!await rendered(request)) return false
    }
    const element = id ? findElement(id) : null
    if (id && !element) return false
    if (edge === 'end') scrollChatToBottom(target)
    else {
      const centered = edge === 'center' && element && target
      const reference = centered ? {
        offsetTop: Math.max(0, (target.clientHeight - element.getBoundingClientRect().height) / 2)
      } : anchor
      if (!await restoreReadingPosition(request, element, reference, reserveSpace) || !isCurrent(request)) return false
    }
    lastScrollTop = target?.scrollTop || 0
    atBottom.value = chatBottomDistance(target) <= BOTTOM_TOLERANCE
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

  // Use one operation for every position change. A visible anchor captured before
  // Vue replaces rows is restored before paint, even during an older-page gesture.
  async function layoutTranscript(preservation = null) {
    const view = virtualScroll.value
    const sessionId = chat.current?.id
    const routeId = routeSessionId.value
    if (disposed || !active.value || !view || routeId && sessionId !== routeId) return
    const preserve = Boolean(preservation)
    const resolveAnchor = transcriptPreparing.value || restoreReconciledAnchor
    if (preserve) cancelLayout()
    else if (userScrolling || operation || positionLoadFailed.value
      || chat.olderMessagesLoading && (revealMessageId || resolveAnchor && !followingBottom.value)) return
    const request = operation = { view, sessionId, routeId, preserve }
    pending = false
    const messageId = revealMessageId
    let anchor = preservation?.anchor || (!followingBottom.value && (readingAnchor || (!transcriptPreparing.value && captureAnchor())))
    let findTarget, searchedMessage
    try {
      if (!preserve) {
        try {
          if (messageId) {
            findTarget = await resolveMessageLink(messageId, request)
            if (!isCurrent(request) || !findTarget) return
            searchedMessage = displayMessages.value[findTarget()]
          }
          if (!searchedMessage && resolveAnchor && !followingBottom.value) {
            if ((chat.loading || chat.transcriptUnverified) && findAnchorIndex(anchor) < 0) return
            if (await loadReadingAnchor(anchor, request) < 0 && isCurrent(request)) {
              // Never reveal the incoming transcript at an inherited offset.
              anchor = null
              resumeFollowingBottom()
              historyWindow.value = null
            }
          }
        } catch {
          if (isCurrent(request)) positionLoadFailed.value = true
          return
        }
        if (!isCurrent(request)) return
        if (searchedMessage) {
          followingBottom.value = false
          anchor = readingAnchor = null
          highlightedMessageId.value = searchedMessage.id
          if (searchedMessage.id !== messageId && searchedMessage.workHistory) {
            setWorkHistoryExpanded(searchedMessage.workHistory.id || searchedMessage.id, true)
          }
        }
      }
      await nextTick()
      if (!isCurrent(request)) return
      if (!preserve) {
        if (resetSizes) view.reset?.()
        else view.refresh?.(-1)
        resetSizes = false
        // Quasar may not emit a virtual-scroll event when its range stays unchanged.
        if (!await rendered(request)) return
      }
      const edge = searchedMessage ? 'center' : followingBottom.value ? 'end' : 'start'
      const index = searchedMessage ? findTarget() : edge === 'end' ? displayMessages.value.length - 1 : findAnchorIndex(anchor)
      const element = await position(request, index, edge, anchor, edge === 'start' && Boolean(anchor && (preserve || resolveAnchor)))
      if (!isCurrent(request) || !element) return
      transcriptPreparing.value = false
      restoreReconciledAnchor = false
      if (searchedMessage) {
        // Focus only after Vue has removed inert.
        await nextTick()
        if (!isCurrent(request)) return
        element.focus?.({ preventScroll: true })
        clearTimeout(highlightTimer)
        highlightTimer = window.setTimeout(() => { highlightedMessageId.value = null }, 2500)
      }
      if (revealMessageId === messageId) revealMessageId = null
      if (!followingBottom.value) readingAnchor = captureAnchor() || anchor
      if (!messageId && !preserve) maybeLoadOlderHistory()
      return true
    } finally {
      if (isCurrent(request)) {
        operation = null
        if (pending) scheduleTranscriptLayout()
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
      sessionId, newer, firstMessage: historyItems.value[0]?.id,
      controller: currentWindow ? new AbortController() : null
    }
    historyRequest = request
    delete failedHistoryCursors.value[cursorKey]
    if (!newer) {
      if (!followingBottom.value) readingAnchor = request.anchor = captureAnchor() || readingAnchor
      clearTimeout(historyProgressTimer)
      if (!showHistoryProgress.value) {
        historyProgressTimer = window.setTimeout(() => { showHistoryProgress.value = true }, HISTORY_PROGRESS_DELAY)
      }
    }
    let positioned = false
    try {
      const pageSize = newer || request.anchor ? SCROLL_HISTORY_PAGE_SIZE : undefined
      if (currentWindow) {
        const page = await chat.fetchMessagePage(sessionId, cursor, pageSize, request.controller.signal, newer)
        if (historyRequest !== request || historyWindow.value !== currentWindow || chat.current?.id !== sessionId) return
        if (page.nextCursor === cursor || newer && page.nextCursor && !page.items?.some(message => message.id === page.nextCursor)) {
          failedHistoryCursors.value[cursorKey] = cursor
          return
        }
        if (newer) readingAnchor = captureAnchor() || readingAnchor
        const [base, preferred] = newer ? [currentWindow, page] : [page, currentWindow]
        const window = {
          ...currentWindow,
          items: mergeMessages(base.items, preferred.items),
          contextSummaries: mergeMessages(base.contextSummaries, preferred.contextSummaries),
          [cursorKey]: page.nextCursor || null
        }
        historyWindow.value = newer && chat.joinHistoryWindow(window) ? null : window
        if (!newer) await nextTick()
      } else {
        await chat.loadOlderMessages(sessionId, pageSize)
        if (historyRequest === request && !historyPaused.value && historyCursor.value === cursor) {
          failedHistoryCursors.value[cursorKey] = cursor
        }
      }
      if (!newer) positioned = await request.positioned
    } catch {
      if (currentWindow && historyRequest === request) failedHistoryCursors.value[cursorKey] = cursor
    } finally {
      if (historyRequest === request) {
        historyRequest = null
        if (!newer) {
          if (olderHistoryFailed.value || !showHistoryProgress.value) resetHistoryProgress()
          else historyProgressTimer = window.setTimeout(resetHistoryProgress, HISTORY_PROGRESS_DELAY)
        }
        if (!positioned) scheduleTranscriptLayout()
        if (request.loadNewerNext) void loadHistory(true)
        else if (positioned) maybeLoadOlderHistory()
      }
    }
  }

  function handleVirtualScroll() {
    if (operation) return
    if (userScrolling && !followingBottom.value) {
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

  function resumeFollowingBottom() {
    followingBottom.value = true
    historyBottomSpace.value = 0
    readingAnchor = null
    if (tabs && positionSessionId) delete tabs.readingPositions[positionSessionId]
  }

  function updateFollowState() {
    if (!active.value) return
    const bottomDistance = chatBottomDistance(target)
    atBottom.value = bottomDistance <= BOTTOM_TOLERANCE
    const movedUp = target.scrollTop < lastScrollTop
    const movedDown = target.scrollTop > lastScrollTop
    lastScrollTop = target.scrollTop
    if (transcriptPreparing.value || operation?.preserve) return
    if (operation && !userScrolling) return
    if (userScrolling && movedUp && historyRequest) historyRequest.loadNewerNext = false
    const follow = chatShouldFollowBottom(followingBottom.value, userScrolling && movedUp,
      !historyWindow.value && userScrolling && movedDown && bottomDistance <= FOLLOW_DISTANCE)
    if (follow && !followingBottom.value) resumeFollowingBottom()
    else followingBottom.value = follow
    const anchor = !operation && !followingBottom.value ? captureAnchor() : null
    if (!operation) readingAnchor = followingBottom.value ? null : anchor || readingAnchor
    if (userScrolling && movedDown) maybeLoadNewerHistory()
    else if (userScrolling && movedUp && !anchor && target.scrollTop <= 0 && displayMessages.value.length) {
      // Bring the loaded slice into view after a large jump; don't wait for it to request history.
      virtualScroll.value?.scrollTo(0, 'start')
    }
    maybeLoadOlderHistory()
    if (userScrolling && !touching) scheduleUserScrollEnd()
  }

  function beginUserScroll() {
    if (!operation?.preserve) cancelLayout()
    revealMessageId = null
    positionLoadFailed.value = false
    restoreReconciledAnchor = false
    userScrolling = true
    clearTimeout(userScrollTimer)
  }

  function scheduleUserScrollEnd() {
    clearTimeout(userScrollTimer)
    userScrollTimer = window.setTimeout(() => {
      userScrolling = false
      // Momentum scrolling can continue after touchend; capture only when it settles.
      if (!transcriptPreparing.value && !followingBottom.value) readingAnchor = captureAnchor() || readingAnchor
      if (deferredReconciliation) {
        const previous = deferredReconciliation
        deferredReconciliation = null
        reconcileReadingPosition(previous)
      }
      scheduleTranscriptLayout()
    }, 180)
  }

  function browseFromTop() {
    if (historyRequest) historyRequest.loadNewerNext = false
    // At the top an upward gesture may not emit a scroll event. Stop following
    // the bottom so a page arriving during that gesture keeps the reading position.
    if (!target || target.scrollTop > 0 || !historyCursor.value) return
    followingBottom.value = false
    readingAnchor = captureAnchor() || readingAnchor
    maybeLoadOlderHistory()
  }
  function browseTowardLatest() {
    // Short windows and overscroll may not emit a scroll event at the edge.
    if (!target || chatBottomDistance(target) > BOTTOM_TOLERANCE) return
    if (historyWindow.value) maybeLoadNewerHistory()
    else if (!followingBottom.value) {
      resumeFollowingBottom()
      scheduleTranscriptLayout()
    }
  }

  function handleTouchStart(event) {
    if (transcriptPreparing.value) return
    touching = true
    touchStartY = event.touches?.[0]?.clientY ?? null
    beginUserScroll()
  }
  function handleTouchMove(event) {
    if (transcriptPreparing.value) return
    if (!userScrolling) beginUserScroll()
    if (chatTouchTowardHistory(event, touchStartY)) browseFromTop()
    else if (touchStartY != null && event.touches?.[0]?.clientY < touchStartY - 8) browseTowardLatest()
  }
  function handleTouchEnd() {
    touching = false
    touchStartY = null
    if (userScrolling) scheduleUserScrollEnd()
  }
  function scrollGesture(direction) {
    if (!direction || transcriptPreparing.value) return
    beginUserScroll()
    if (direction < 0) browseFromTop()
    else browseTowardLatest()
    scheduleUserScrollEnd()
  }
  function handleScrollAreaMouseDown(event) {
    if (transcriptPreparing.value || event.button !== 0 || !target || target.contains(event.target)) return
    beginUserScroll()
    window.removeEventListener('mouseup', scheduleUserScrollEnd)
    window.addEventListener('mouseup', scheduleUserScrollEnd, { once: true })
  }

  function stopUserScroll() {
    touching = userScrolling = false
    touchStartY = null
    clearTimeout(userScrollTimer)
    window.removeEventListener('mouseup', scheduleUserScrollEnd)
  }

  function enableFollowMode() {
    cancelLayout()
    revealMessageId = null
    positionLoadFailed.value = false
    stopUserScroll()
    resumeFollowingBottom()
    deferredReconciliation = null
    restoreReconciledAnchor = false
    if (historyWindow.value) {
      resetHistoryPaging()
      transcriptPreparing.value = true
      historyWindow.value = null
    }
    scheduleTranscriptLayout(true)
  }

  watch(() => tabs?.followLatestRequest, request => {
    if (request && request.sessionId === routeSessionId.value && request.sessionId === chat.current?.id) {
      enableFollowMode()
    }
  })

  watch([() => chat.current?.id, routeSessionId, routeMessageId], ([sessionId], previous = []) => {
    cancelLayout()
    deferredReconciliation = null
    restoreReconciledAnchor = false
    positionLoadFailed.value = false
    failedHistoryCursors.value = {}
    revealMessageId = routeMessageId.value
    const switched = sessionId !== previous[0] || routeSessionId.value !== previous[1]
    if (switched || historyWindow.value) {
      historyWindow.value = null
      resetHistoryPaging()
      historyBottomSpace.value = 0
      if (switched) {
        positionSessionId = sessionId || null
        stopUserScroll()
      }
      readingAnchor = switched ? tabs?.readingPositions[sessionId] || null : null
      followingBottom.value = !readingAnchor
      transcriptPreparing.value = Boolean(sessionId)
      resetSizes = true
    }
    scheduleTranscriptLayout()
  }, { immediate: true, flush: 'sync' })

  function reconcileReadingPosition(previous) {
    if (followingBottom.value || revealMessageId || !virtualScroll.value) return
    let anchor = readingAnchor
    if (anchor && findAnchorIndex(anchor) < 0) {
      if (chat.fetchMessageWindow && historyCursor.value && STORED_MESSAGE_ID.test(anchor.messageId)) {
        // A bounded reopen may not reach this row. Reopen its section directly
        // instead of paging the gap or discarding the saved position.
        restoreReconciledAnchor = true
        return
      }
      // Local rows cannot be looked up by ID. Prefer a surviving nearby row.
      const index = previous.findIndex(message => rowId(message) === anchor.id || message.id === anchor.messageId)
      const available = new Set(displayMessages.value.map(rowId))
      const neighbor = [...previous.slice(0, index + 1).reverse(), ...previous.slice(index + 1)]
        .find(message => available.has(rowId(message)))
      anchor = neighbor ? { ...anchor, id: rowId(neighbor), messageId: neighbor.id } : null
    }
    readingAnchor = anchor
    if (!anchor) resumeFollowingBottom()
  }

  watch([displayMessages, () => chat.current], ([, session], [previous, oldSession]) => {
    const request = historyRequest
    if (active.value && request && !request.newer && !request.positioned && virtualScroll.value
      && !revealMessageId && routeSessionId.value === request.sessionId
      && chat.current?.id === request.sessionId && historyItems.value[0]?.id !== request.firstMessage) {
      const anchor = !followingBottom.value && (captureAnchor() || request.anchor || readingAnchor)
      if (followingBottom.value || anchor) {
        request.positioned = layoutTranscript({ anchor })
        return
      }
    }
    const reconciled = !historyWindow.value && session && session !== oldSession && session.id === oldSession?.id && !chat.loading
    if (reconciled && transcriptPreparing.value) cancelLayout()
    if (reconciled && !transcriptPreparing.value && !followingBottom.value) {
      if (active.value) readingAnchor = captureAnchor() || readingAnchor
      if (userScrolling) deferredReconciliation = previous
      else {
        reconcileReadingPosition(previous)
        if (readingAnchor && !restoreReconciledAnchor) {
          void layoutTranscript({ anchor: readingAnchor })
          return
        }
        cancelLayout()
      }
    }
    scheduleTranscriptLayout()
  }, { flush: 'pre' })
  watch(() => chat.loading, loading => {
    if (loading) cancelLayout()
    else scheduleTranscriptLayout()
  }, { flush: 'sync' })
  watch(historyPaused, paused => {
    if (!paused) scheduleTranscriptLayout()
  })
  watch(() => chat.olderMessagesLoading, loading => {
    if (!loading) scheduleTranscriptLayout()
  })
  watch(messageSize, () => scheduleTranscriptLayout(true), { flush: 'pre' })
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
    scroll: updateFollowState, touchstart: handleTouchStart, touchmove: handleTouchMove,
    touchend: handleTouchEnd, touchcancel: handleTouchEnd, wheel: event => scrollGesture(chatScrollWheel(event))
  }
  onMounted(() => {
    target = scrollArea.value?.getScrollTarget?.() || null
    lastScrollTop = target?.scrollTop || 0
    for (const [event, listener] of Object.entries(listeners)) target?.addEventListener(event, listener, { passive: true })
    if (typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(() => scheduleTranscriptLayout())
      if (scrollContent.value) observer.observe(scrollContent.value)
      if (target) observer.observe(target)
    }
    scheduleTranscriptLayout()
  })
  onBeforeUnmount(() => {
    savePosition()
    disposed = true
    cancelLayout()
    resetHistoryPaging()
    stopUserScroll()
    observer?.disconnect()
    for (const [event, listener] of Object.entries(listeners)) target?.removeEventListener(event, listener)
  })

  return {
    followingBottom, transcriptPreparing, highlightedMessageId, positionLoadFailed, retryPositionLoad,
    scheduleTranscriptLayout, loadHistory, olderHistoryFailed, newerHistoryFailed,
    showHistoryProgress, historyBottomSpace, showScrollToBottom, enableFollowMode,
    beginActivityResize, handleVirtualScroll,
    handleScrollKey: event => scrollGesture(chatScrollKey(event)), handleScrollAreaMouseDown,
    scrollToTop: () => { if (target) target.scrollTop = 0 }
  }
}
