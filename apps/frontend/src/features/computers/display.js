export const UPDATE_REQUIRED = 'Update erforderlich'

export function agentAvailable(agent) {
  return Boolean(agent?.connected && !agent.updateRequired)
}

export function agentDisplayName(agent) {
  if (!agent) return ''
  return agent.displayName || agent.alias?.trim() || agent.computerName?.trim()
    || (agent.id ? `Computer ${agent.id.slice(0, 8)}` : 'Computer')
}

export function agentChoiceLabel(agent) {
  const name = agentDisplayName(agent)
  return agent?.updateRequired ? `${name} (${UPDATE_REQUIRED})` : name
}

export function agentOption(agent) {
  return { label: agentChoiceLabel(agent), value: agent.id, disable: Boolean(agent.updateRequired) }
}

export function agentPlatformLabel(platform) {
  return { linux: 'Linux', win32: 'Windows', darwin: 'macOS' }[platform] || platform || 'Unbekannt'
}
