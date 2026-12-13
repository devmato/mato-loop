import { getChunks, getOriginalDoc } from '@codemirror/merge'
import { EditorSelection } from '@codemirror/state'

const deletedBlock = node => (node?.nodeType === 1 ? node : node?.parentElement)?.closest('.cm-deletedChunk')

function originalBlock(view, block) {
  if (!view.contentDOM.contains(block)) return null
  const doc = getOriginalDoc(view.state)
  const position = view.posAtDOM(block)
  const chunk = getChunks(view.state)?.chunks.find(chunk => chunk.fromB === position)
  const lines = [...block.querySelectorAll('.cm-deletedLine')]
  // Never guess if the merge widget does not match the original text at this position.
  return chunk && lines.map(line => line.textContent).join('\n') === doc.sliceString(chunk.fromA, chunk.endA)
    ? { doc, chunk, lines } : null
}

export function reviewSelection(view, touch) {
  const selection = view.dom.ownerDocument.getSelection()
  if (!selection?.rangeCount || selection.isCollapsed) return touch ? null : view.state.selection.main
  const range = selection.getRangeAt(0)
  const start = deletedBlock(range.startContainer), end = deletedBlock(range.endContainer)
  if (!start && !end && !touch) return view.state.selection.main
  if (!view.contentDOM.contains(range.commonAncestorContainer)) return null
  // Native selection handles need not focus or update a read-only CodeMirror view.
  if (!start && !end) return EditorSelection.range(view.posAtDOM(selection.anchorNode, selection.anchorOffset),
    view.posAtDOM(selection.focusNode, selection.focusOffset))
  const original = start && start === end && originalBlock(view, start)
  if (!original) return null
  function offset(node, index) {
    const line = original.lines.find(line => line.contains(node))
    if (!line) return null
    const prefix = range.cloneRange()
    prefix.selectNodeContents(line)
    prefix.setEnd(node, index)
    return original.doc.line(original.doc.lineAt(original.chunk.fromA).number + original.lines.indexOf(line)).from
      + prefix.toString().length
  }
  const from = offset(range.startContainer, range.startOffset), to = offset(range.endContainer, range.endOffset)
  return from != null && to != null && from < to
    ? { doc: original.doc, from, to, range, head: selection.focusNode === range.startContainer && selection.focusOffset === range.startOffset ? from : to } : null
}
