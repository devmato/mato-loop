export function quotePosition(bounds, selection, size) {
  const gap = 8
  const above = {
    space: Math.max(0, Math.min(selection.top, bounds.bottom) - bounds.top - gap * 2),
    bottom: Math.min(selection.top, bounds.bottom) - gap
  }
  const below = {
    space: Math.max(0, bounds.bottom - Math.max(selection.bottom, bounds.top) - gap * 2),
    top: Math.max(selection.bottom, bounds.top) + gap
  }
  const candidates = selection.preferAbove ? [above, below] : [below, above]
  const side = candidates.find(candidate => candidate.space >= size.height)
    ?? (above.space >= below.space ? above : below)
  const top = side === above ? above.bottom - Math.min(size.height, side.space) : below.top
  const left = (selection.left + selection.right - size.width) / 2
  return {
    top: `${top}px`,
    left: `${Math.min(Math.max(left, bounds.left + gap), Math.max(bounds.left + gap, bounds.right - size.width - gap))}px`,
    maxHeight: `${side.space}px`
  }
}

export function selectionExtent(rects, backward) {
  const top = Math.min(...rects.map(r => r.top)), bottom = Math.max(...rects.map(r => r.bottom))
  return {
    top, bottom,
    left: Math.min(...rects.map(r => r.left)), right: Math.max(...rects.map(r => r.right)),
    preferAbove: backward || bottom - top < Math.min(...rects.map(r => r.bottom - r.top)) * 3.5
  }
}

export function selectionActionPosition(bounds, rects, size, backward = false, touch = false) {
  const visible = Array.from(rects, r => ({ left: Math.max(bounds.left, r.left), right: Math.min(bounds.right, r.right),
    top: Math.max(bounds.top, r.top), bottom: Math.min(bounds.bottom, r.bottom) })).filter(r => r.left < r.right && r.top < r.bottom)
  if (!visible.length || bounds.right - bounds.left < size + 16) return null
  const position = actionPosition(bounds, selectionExtent(visible, backward), { width: size, height: size }, touch)
  return parseFloat(position.maxHeight) >= size ? position : null
}

export function actionPosition(bounds, selection, size, touch) {
  return quotePosition(bounds, touch ? { ...selection, preferAbove: false } : selection, size)
}
