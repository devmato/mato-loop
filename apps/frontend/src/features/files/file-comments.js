import { randomUuid } from 'src/utils/random-id'
import { renamedPath } from './state'

const STORAGE = 'matoLoop.fileComment.v1:'
const CONTEXT = 32

export function fileCommentScope(owner, target) {
  if (!owner || !target || target.readOnly || target.revision != null) return null
  const root = target.scope === 'filesystem' ? target.executionAgentId : target.rootIdentity
  return root ? { owner, target, key: JSON.stringify([target.scope, root, target.path]) } : null
}

const ownerPrefix = (owner) => STORAGE + JSON.stringify(owner) + ':'
const commentKey = (owner, id) => ownerPrefix(owner) + id

export function readFileComment(owner, id) {
  try {
    return owner && id ? JSON.parse(localStorage.getItem(commentKey(owner, id))) : null
  } catch {
    return null
  }
}

export function readFileComments(scope) {
  if (!scope) return []
  return readOwnerComments(scope.owner).filter(comment => comment.fileKey === scope.key)
    .sort((a, b) => a.createdAt - b.createdAt)
}

function readOwnerComments(owner) {
  const prefix = ownerPrefix(owner)
  return Object.keys(localStorage)
    .filter(key => key.startsWith(prefix))
    .map(key => readFileComment(owner, key.slice(prefix.length)))
    .filter(Boolean)
}

export function writeFileComment(scope, comment) {
  const item = { ...comment, id: comment.id || randomUuid(), createdAt: comment.createdAt ?? Date.now(), fileKey: scope.key, target: scope.target }
  localStorage.setItem(commentKey(scope.owner, item.id), JSON.stringify(item))
  return item
}

export function deleteFileComment(scope, id) {
  localStorage.removeItem(commentKey(scope.owner, id))
}

export function updateFileCommentAnchor(scope, previous, anchor) {
  const current = readFileComment(scope.owner, previous.id)
  if (current?.fileKey !== scope.key) return null
  if (JSON.stringify(current.anchor) !== JSON.stringify(previous.anchor)) return null
  return writeFileComment(scope, { ...current, anchor })
}

export function renameFileComments(owner, source, destination) {
  if (!fileCommentScope(owner, source) || source.path === destination) return
  for (const { id } of readOwnerComments(owner)) {
    const comment = readFileComment(owner, id)
    const target = comment?.target
    if (!target || target.scope !== source.scope) continue
    const sameRoot = source.scope === 'filesystem'
      ? target.executionAgentId === source.executionAgentId : target.rootIdentity === source.rootIdentity
    if (!sameRoot) continue
    const path = renamedPath(target.path, source.path, destination)
    if (path === target.path) continue
    const scope = fileCommentScope(owner, { ...target, path, name: path.split('/').at(-1) })
    if (scope) writeFileComment(scope, comment)
  }
}

// A version hint, not an identity or security check. Resolve against exact text too.
export function commentDocumentKey(text) {
  let hash = 0x811c9dc5
  for (let i = 0; i < text.length; i++) hash = Math.imul(hash ^ text.charCodeAt(i), 0x01000193)
  return `${text.length}:${hash >>> 0}`
}

export function captureFileAnchor(doc, from, to, text = doc.toString(), documentKey = commentDocumentKey(text)) {
  const contextStart = Math.max(0, from - CONTEXT)
  const context = text.slice(contextStart, to + CONTEXT)
  return {
    from, documentKey, text: text.slice(from, to),
    before: text.slice(contextStart, from), after: text.slice(to, to + CONTEXT),
    unique: text.indexOf(context) === contextStart && text.indexOf(context, contextStart + 1) === -1,
    firstLine: doc.lineAt(from).number, lastLine: doc.lineAt(to - 1).number
  }
}

export function resolveFileAnchor(anchor, text, documentKey = commentDocumentKey(text)) {
  const context = anchor.before + anchor.text + anchor.after
  if (documentKey === anchor.documentKey && text.startsWith(context, anchor.from - anchor.before.length)) {
    return { from: anchor.from, to: anchor.from + anchor.text.length }
  }
  if (!anchor.unique) return null
  const first = text.indexOf(context)
  if (first < 0 || text.indexOf(context, first + 1) !== -1) return null
  const from = first + anchor.before.length
  return { from, to: from + anchor.text.length }
}

export function mapFileAnchor(range, changes, doc, expected) {
  const from = changes.mapPos(range.from, 1)
  const to = changes.mapPos(range.to, -1)
  if (from >= to || doc.sliceString(from, to, '\n') !== expected) return null
  let touched = false
  changes.iterChangedRanges((start, end) => { if (start < range.to && end > range.from) touched = true })
  return touched ? null : { from, to }
}

export function fileCommentQuote(comment, anchor = comment.anchor) {
  const { firstLine, lastLine } = anchor
  return {
    text: anchor.text,
    comment: comment.body,
    file: { path: comment.target.path, firstLine, lastLine, commentId: comment.id,
      ...(anchor.originalCommit ? { originalCommit: anchor.originalCommit } : {}) }
  }
}

// Shared by the desktop and mobile Control Center, which have different parents.
export const fileCommentComposerKey = Symbol('file comment composer')
