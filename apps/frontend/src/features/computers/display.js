export const UPDATE_REQUIRED = 'Update erforderlich'

export function agentAvailable(agent) {
  return Boolean(agent?.connected && !agent.resetPending && !agent.updateRequired)
}

export function canWake(agent) {
  return Boolean(agent?.integrated && !agent.resetPending && !agent.updateRequired && ['sleeping', 'starting'].includes(agent.powerState))
}

// For launch controls only. A live operation still requires the connected agent's capabilities.
export function canLaunch(agent, operation) {
  return canWake(agent) || (agentAvailable(agent) && (!operation || agent.operations?.includes(operation) === true))
}

export function agentStatusLabel(agent) {
  if (agent.resetPending) return 'Zurücksetzen ausstehend'
  if (agent.updateRequired) return UPDATE_REQUIRED
  if (canWake(agent)) return agent.powerState === 'starting' ? 'Wird gestartet' : 'Ruhezustand'
  if (!agent.integrated) {
    if (agent.pairingState === 'unpaired') return 'Nicht gekoppelt'
    if (agent.pairingState === 'pending') return 'Kopplung ausstehend'
  }
  return agent.connected ? 'Verbunden' : 'Offline'
}

export function agentIcon(agent) {
  if (canWake(agent)) return agent.powerState === 'starting' ? 'hourglass_top' : 'bedtime'
  return agent?.connected === false ? 'cloud_off' : 'computer'
}

export function agentIconColor(agent) {
  if (!agent) return undefined
  if (canWake(agent)) return 'orange-8'
  return agent.connected ? 'positive' : 'grey-6'
}

export function agentDisplayName(agent) {
  if (!agent) return ''
  const name = agent.displayName || agent.alias?.trim() || agent.computerName?.trim()
    || (agent.id ? `Computer ${agent.id.slice(0, 8)}` : 'Computer')
  return agent.integrated ? `${name} (Integriert)` : name
}

export function agentChoiceLabel(agent) {
  const name = agentDisplayName(agent)
  if (agent?.resetPending) return `${name} · ${agentStatusLabel(agent)}`
  return agent?.updateRequired ? `${name} (${UPDATE_REQUIRED})` : name
}

export function agentOption(agent) {
  return {
    label: agentChoiceLabel(agent), value: agent.id, disable: Boolean(agent.updateRequired || agent.resetPending), icon: agentIcon(agent),
    iconColor: agentIconColor(agent),
    ariaLabel: `${agentDisplayName(agent)}: ${agentStatusLabel(agent)}`,
    caption: agent.integrated || agent.connected ? agent.computerName || agent.platform : agentStatusLabel(agent)
  }
}

export function agentPlatformLabel(platform) {
  return { linux: 'Linux', win32: 'Windows', darwin: 'macOS' }[platform] || platform || 'Unbekannt'
}
