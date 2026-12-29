import { api } from 'src/boot/axios'
import { parentPath } from './state'

// Snapshot the actual root, not the current chat's computer or working folder.
export function locationFor(workspace, mount) {
  const { scope, rootIdentity, currentDirectory, workspaceContext } = workspace
  if (scope === 'filesystem') return { scope, executionAgentId: workspaceContext.executionAgentId, currentDirectory }
  return { scope, rootIdentity, mount: scope === 'session' ? mount : '' }
}

export function sameStorage(a, b) {
  return a.scope === b.scope && (a.scope === 'filesystem'
    ? a.executionAgentId === b.executionAgentId : a.rootIdentity === b.rootIdentity)
}

export function childPath(parent, name) {
  return parent === '.' ? name : `${parent.replace(/\/$/u, '')}/${name}`
}

export function mutable(entry) {
  return !entry.system && ['directory', 'file'].includes(entry.kind)
}

export function canTransfer(batch, target, folder) {
  const { source, entries, move } = batch
  const same = sameStorage(source, target)
  if (!same && (move || (source.scope === 'vfs' && target.scope === 'vfs'))) return false
  return entries.length > 0 && entries.every(entry => {
    if (!mutable(entry)) return false
    if (entry.kind === 'directory' && (!same || (!move && source.scope === 'vfs'))) return false
    if (!same) return true
    if (entry.path === folder || folder.startsWith(`${entry.path}/`)) return false
    return !move || parentPath(entry.path) !== folder
  })
}

export async function transferEntry({ source, move }, { path, name }, target) {
  const destination = childPath(target.folder, name)
  const body = { path, destination, destination_scope: target.scope }
  const params = { scope: source.scope }
  if (!move) params.rename_on_conflict = true
  // Use one binding for both sides of transfers between personal storage and a mounted session.
  if ([source.scope, target.scope].includes('vfs') && ![source.scope, target.scope].includes('filesystem')) {
    params.scope = body.destination_scope = 'vfs'
    params.root_identity = source.scope === 'vfs' ? source.rootIdentity : target.rootIdentity
    if (source.mount) body.path = childPath(source.mount, path)
    if (target.mount) body.destination = childPath(target.mount, destination)
  } else {
    if (source.scope === 'filesystem') {
      params.execution_agent_id = source.executionAgentId
      params.current_directory = source.currentDirectory
    } else if (source.scope === 'session') params.session_id = source.rootIdentity
    else params.root_identity = source.rootIdentity
    if (target.scope === 'filesystem') {
      body.destination_execution_agent_id = target.executionAgentId
      body.destination_current_directory = target.currentDirectory
    } else if (target.scope === 'session') body.destination_session_id = target.rootIdentity
    else body.destination_root_identity = target.rootIdentity
  }
  const { data } = await api.post(move ? '/workspace/entries/move' : '/workspace/entries/copy', body, { params, suppressErrorToast: true })
  // Mounted sessions display relative paths even when the transfer addressed an absolute VFS path.
  return childPath(target.folder, data.entry.name)
}
