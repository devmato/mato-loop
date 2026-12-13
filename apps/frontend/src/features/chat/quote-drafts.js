const QUOTE = '> [!QUOTE]'
const COMMENT = '> [!COMMENT]'
const FILE = '> [!FILE]'

function parseFileSource(value) {
  const match = /^(.*):(\d+)(?:–(\d+))?(?: · Alter Stand ([0-9a-f]{40}|[0-9a-f]{64}))? \(([0-9a-f-]{36})\)$/u.exec(value)
  if (!match?.[1]) return null
  const firstLine = Number(match[2])
  const lastLine = Number(match[3] ?? match[2])
  if (!Number.isSafeInteger(firstLine) || !Number.isSafeInteger(lastLine) || firstLine < 1 || lastLine < firstLine) return null
  return { path: match[1], firstLine, lastLine, commentId: match[5], ...(match[4] ? { originalCommit: match[4] } : {}) }
}

export function fileSourceLabel(file, path = file.path, full = false) {
  const lines = `${path}:${file.firstLine}${file.lastLine === file.firstLine ? '' : `–${file.lastLine}`}`
  return file.originalCommit ? `${lines} · Alter Stand ${full ? file.originalCommit : file.originalCommit.slice(0, 7)}` : lines
}

function codeFence(fence, line) {
  const delimiter = /^ {0,3}(`{3,}|~{3,})(.*)$/u.exec(line)
  if (!delimiter) return fence
  if (!fence) return delimiter[1]
  return delimiter[1][0] === fence[0] && delimiter[1].length >= fence.length && !delimiter[2].trim() ? null : fence
}

function closeCodeFence(text) {
  if (!text.includes('```') && !text.includes('~~~')) return text
  const fence = text.split('\n').reduce(codeFence, null)
  return text + (fence ? `\n${fence}` : '')
}

// Readable Markdown keeps quotes intact across existing draft, queue and undo flows.
export function quotedMessage(blocks) {
  const block = (marker, value) => [marker, ...value.split('\n').map(line => `> ${line}`)].join('\n')
  return blocks.filter(item => item.type === 'quote' || item.text).map((item, index, items) => {
    if (item.type === 'text') {
      return items[index + 1]?.type === 'quote' ? closeCodeFence(item.text) : item.text
    }
    const source = item.file && `${fileSourceLabel(item.file, item.file.path, true)} (${item.file.commentId})`
    return [block(QUOTE, item.text), ...(source ? [block(FILE, source)] : []), ...(item.comment ? [block(COMMENT, item.comment)] : [])].join('\n\n')
  }).join('\n\n')
}

export function parseQuotedMessage(content = '') {
  if (!content.includes(QUOTE)) return [{ type: 'text', text: content }]
  const lines = content.split('\n')
  const blocks = []
  let cursor = 0
  let start = 0
  let fence = null
  function readBlock() {
    const start = ++cursor
    while (lines[cursor] === '>' || lines[cursor]?.startsWith('> ')) cursor += 1
    const value = lines.slice(start, cursor).map(line => line.slice(2)).join('\n')
    if (lines[cursor] === '') cursor += 1
    return value
  }
  while (cursor < lines.length) {
    const line = lines[cursor]
    fence = codeFence(fence, line)
    if (!fence && line === QUOTE) {
      const quoteStart = cursor
      const text = readBlock()
      if (text.trim()) {
        const preceding = lines.slice(start, quoteStart).join('\n')
        blocks.push({ type: 'text', text: preceding.endsWith('\n') ? preceding.slice(0, -1) : preceding })
        let file = null
        if (lines[cursor] === FILE) {
          const sourceStart = cursor
          file = parseFileSource(readBlock())
          if (!file) cursor = sourceStart
        }
        const comment = lines[cursor] === COMMENT ? readBlock() : ''
        blocks.push({ type: 'quote', text, comment, ...(file ? { file } : {}) })
        start = cursor
        continue
      }
      cursor = quoteStart
    }
    cursor += 1
  }
  blocks.push({ type: 'text', text: lines.slice(start).join('\n') })
  return blocks
}

export function readComposerDraft(content) {
  const blocks = parseQuotedMessage(content)
  const quotes = blocks.filter(block => block.type === 'quote')
  return {
    text: blocks.filter(block => block.type === 'text' && block.text).map(block => block.text).join('\n\n'),
    quotes,
    quoteMarkdown: quotedMessage(quotes)
  }
}

function appendQuoteMarkdown(text, quoteMarkdown) {
  return text && quoteMarkdown ? `${text}\n\n${quoteMarkdown}` : text || quoteMarkdown
}

export function composerDraftContent(text, quoteMarkdown) {
  return appendQuoteMarkdown(quoteMarkdown ? closeCodeFence(text) : text, quoteMarkdown)
}

export function editComposerDraft(draft, text, quotes = draft.quotes) {
  const quoteMarkdown = quotes === draft.quotes ? draft.quoteMarkdown : quotedMessage(quotes)
  const closedText = quoteMarkdown ? closeCodeFence(text) : text
  const content = appendQuoteMarkdown(closedText, quoteMarkdown)
  // Only the editable text can introduce literal Markdown quotes. Never parse the cached suffix back.
  const pasted = closedText.includes(QUOTE) ? readComposerDraft(closedText) : null
  return pasted?.quotes.length ? {
    content,
    text: pasted.text,
    quotes: [...pasted.quotes, ...quotes],
    quoteMarkdown: appendQuoteMarkdown(pasted.quoteMarkdown, quoteMarkdown)
  } : { content, text: closedText, quotes, quoteMarkdown }
}
