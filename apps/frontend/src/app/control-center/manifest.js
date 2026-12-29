import { agentAvailable, canLaunch, canWake } from 'src/features/computers/display'

export const controlCenterIntegrationManifest = Object.freeze([
  { id: 'session', label: 'Session', icon: 'tune', fixed: true },
  { id: 'agent-coding', label: 'Agent-Coding', icon: 'smart_toy' },
  { id: 'git', label: 'Git', icon: 'account_tree' },
  { id: 'files', label: 'Ablage', icon: 'folder_open' },
  { id: 'automation', label: 'Automationen', icon: 'schedule' },
  { id: 'computer-files', label: 'Computer-Dateien', icon: 'folder_shared' },
  { id: 'mail', label: 'E-Mail', icon: 'mail' },
  { id: 'onedrive', label: 'OneDrive', icon: 'cloud' },
  { id: 'tbs-desk', label: 'tbs.Desk', icon: 'confirmation_number' },
  { id: 'coding', label: 'OpenCode', icon: 'code' },
  { id: 'terminal', label: 'Terminal', icon: 'terminal' },
  { id: 'browser', label: 'Browser', icon: 'web' },
  { id: 'file-viewer', label: 'Datei', icon: 'description', resource: true }
])

export const controlCenterFixedAppIds = new Set(
  controlCenterIntegrationManifest.filter((item) => item.fixed).map((item) => item.id)
)

export const controlCenterGlobalSectionManifest = Object.freeze([
  { id: 'notifications', label: 'Benachrichtigungen', icon: 'notifications' }
])

export const controlCenterIntegrationIds = new Set(controlCenterIntegrationManifest.map((item) => item.id))
export const controlCenterGlobalSectionIds = new Set(controlCenterGlobalSectionManifest.map((item) => item.id))

export function mailControlCenterAvailable(mail) {
  return mail.accountsLoaded && mail.accounts.length > 0
}

export function oneDriveControlCenterAvailable(oneDrive) {
  return oneDrive.accountsLoaded && oneDrive.accounts.length > 0
}

export function tbsDeskControlCenterAvailable(integrations) {
  return Boolean(integrations.tbsDesk.accounts.some((account) => account.enabled))
}

export function codingControlCenterAvailable(project) {
  return Boolean(project)
}

export function computerFilesControlCenterAvailable(context, executionAgents) {
  return canLaunch(executionAgents.byId(context?.preferredExecutionAgentId), 'filesystem.list')
}

export function gitControlCenterAvailable(context, executionAgents) {
  const agent = executionAgents.byId(context?.preferredExecutionAgentId)
  return Boolean(context?.currentDirectory && agentAvailable(agent) && agent.operations?.includes('git.repository'))
}

export function browserControlCenterAvailable(context, executionAgents, integrations, integrationId = null) {
  return Boolean(context?.preferredExecutionAgentId && integrations.adapterAvailable('browser', 'personal')
    && canLaunch(executionAgents.byId(context.preferredExecutionAgentId))
    && integrations.browser.instances.some((item) => item.enabled
      && item.executionAgentId === context.preferredExecutionAgentId
      && (!integrationId || item.id === integrationId)))
}

export function gitLaunchAvailable(context, agents) {
  return Boolean(context?.currentDirectory && canLaunch(agents.byId(context.preferredExecutionAgentId), 'git.repository'))
}

export function terminalLaunchAvailable(context, agents) {
  const { available, agent } = terminalControlCenterState(context, agents)
  return available || canWake(agent)
}

export const TERMINAL_OPERATIONS = Object.freeze([
  'terminal.open',
  'terminal.read',
  'terminal.write',
  'terminal.resize',
  'terminal.close'
])

export function terminalControlCenterState(context, executionAgents) {
  const agentId = context?.preferredExecutionAgentId
  if (!agentId) return { available: false, reason: 'missing', agent: null }
  const agent = executionAgents.byId(agentId)
  if (!agent) return { available: false, reason: 'missing', agent: null }
  if (agent.updateRequired) return { available: false, reason: 'updateRequired', agent }
  if (!agent.connected) return { available: false, reason: 'offline', agent }
  const available = TERMINAL_OPERATIONS.every((operation) => agent.operations?.includes(operation))
  return { available, reason: available ? null : 'unsupported', agent }
}
