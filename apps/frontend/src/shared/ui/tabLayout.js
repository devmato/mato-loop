const minTabWidth = 120
export const tabMenuWidth = 56

export function fittingTabs(tabs, width, isActive, priority) {
  if (tabs.length * minTabWidth <= width) return tabs
  const count = Math.max(1, Math.floor((width - tabMenuWidth) / minTabWidth))
  const active = tabs.find(isActive)
  const others = tabs.filter(tab => tab !== active)
  if (priority) others.sort(priority)
  // Priority determines which tabs fit, never their displayed order.
  const visible = new Set(others.slice(0, active ? count - 1 : count))
  return tabs.filter(tab => tab === active || visible.has(tab))
}
