import { defineStore } from 'pinia'
import { api } from 'src/boot/axios'

const removalKey = (accountId, token) => JSON.stringify([accountId, token])

function list(value, key) {
  return Array.isArray(value) ? value : value?.[key] || value?.items || []
}

function normalizeAccount(account) {
  return { ...account, id: account.id || account.integrationId }
}

function normalizeMailbox(mailbox) {
  const flags = (mailbox.flags || []).map((flag) => flag.toLowerCase())
  const role = mailbox.role
    || (flags.some((flag) => flag.includes('inbox')) ? 'inbox' : flags.some((flag) => flag.includes('draft')) ? 'drafts' : null)
  return { ...mailbox, key: mailbox.key || mailbox.name, label: mailbox.label || mailbox.name, role }
}

function normalizeMessage(message) {
  const flags = (message.flags || []).map((flag) => flag.toLowerCase())
  return {
    ...message,
    token: message.token || message.messageToken,
    unread: message.unread ?? !flags.some((flag) => flag.includes('seen')),
    isDraft: message.isDraft ?? flags.some((flag) => flag.includes('draft')),
    attachments: (message.attachments || []).map((attachment) => ({
      ...attachment,
      token: attachment.token || attachment.attachmentToken
    }))
  }
}

function multipart(payload, replaceAttachments = false) {
  const data = new FormData()
  if (payload.unchanged) {
    data.append('expectedVersion', payload.expectedVersion)
    return data
  }
  for (const field of ['to', 'cc', 'bcc']) {
    for (const value of payload[field] || []) data.append(field, value)
  }
  data.append('subject', payload.subject || '')
  data.append('body', payload.body || '')
  if (payload.expectedVersion) data.append('expectedVersion', payload.expectedVersion)
  if (payload.bodyFormat) data.append('bodyFormat', payload.bodyFormat)
  if (payload.preserveBody) data.append('preserveBody', 'true')
  if (payload.replyTo) data.append('replyTo', payload.replyTo)
  for (const attachment of payload.existingAttachments || []) {
    data.append('retainedAttachmentToken', attachment.token)
  }
  for (const file of payload.files || []) data.append('attachments', file, file.name)
  if (replaceAttachments) data.append('replaceAttachments', 'true')
  return data
}

export const useMailStore = defineStore('mail', {
  state: () => ({
    accounts: [],
    accountsLoaded: false,
    accountsLoading: false,
    accountsLoadFailed: false,
    accountId: null,
    mailboxKey: null,
    query: null,
    mailboxes: [],
    mailboxParentKey: null,
    nextMailboxCursor: null,
    mailboxesLoading: false,
    mailboxesLoadFailed: false,
    messages: [],
    pendingRemovals: new Set(),
    removedDuringLoad: new Set(),
    nextCursor: null,
    messagesLoading: false,
    messagesLoadFailed: false,
    detail: null,
    detailLoading: false,
    attachmentsLoading: false,
    detailLoadFailed: false,
    accountsVersion: 0,
    mailboxesVersion: 0,
    messagesVersion: 0,
    detailVersion: 0
  }),
  getters: {
    removalPending: (state) => (accountId, token) => state.pendingRemovals.has(removalKey(accountId, token)),
    visibleMessages: (state) => state.messages.filter((message) => !state.pendingRemovals.has(removalKey(state.accountId, message.token)))
  },
  actions: {
    async fetchAccounts() {
      const version = ++this.accountsVersion
      this.accountsLoading = true
      this.accountsLoadFailed = false
      try {
        const { data } = await api.get('/mail/accounts')
        if (version !== this.accountsVersion) return
        this.accounts = list(data, 'accounts').map(normalizeAccount)
        this.accountsLoaded = true
        return this.accounts
      } catch (error) {
        if (version === this.accountsVersion) this.accountsLoadFailed = true
        throw error
      } finally {
        if (version === this.accountsVersion) this.accountsLoading = false
      }
    },
    async fetchMailboxes(accountId, parentKey = null, cursor = null) {
      const version = ++this.mailboxesVersion
      const append = Boolean(cursor && this.accountId === accountId && this.mailboxParentKey === parentKey)
      if (this.accountId !== accountId) {
        this.mailboxes = []
        this.mailboxParentKey = null
        this.nextMailboxCursor = null
        this.messages = []
        this.nextCursor = null
        this.clearDetail()
      }
      this.accountId = accountId
      this.mailboxesLoading = true
      this.mailboxesLoadFailed = false
      try {
        const path = `/mail/accounts/${accountId}/mailboxes`
        const params = { ...(parentKey ? { parentKey } : {}), ...(append ? { cursor } : {}) }
        const { data } = Object.keys(params).length
          ? await api.get(path, { params })
          : await api.get(path)
        if (version !== this.mailboxesVersion || this.accountId !== accountId) return
        if (this.mailboxParentKey !== parentKey) {
          this.messages = []
          this.nextCursor = null
          this.clearDetail()
        }
        const items = list(data, 'mailboxes').map(normalizeMailbox)
        this.mailboxes = append ? [...this.mailboxes, ...items] : items
        this.mailboxParentKey = parentKey
        this.nextMailboxCursor = data?.nextCursor ?? null
        return this.mailboxes
      } catch (error) {
        if (version === this.mailboxesVersion) this.mailboxesLoadFailed = true
        throw error
      } finally {
        if (version === this.mailboxesVersion) this.mailboxesLoading = false
      }
    },
    async fetchMessages(accountId, mailboxKey, cursor = null, query = null) {
      query = query?.trim() || null
      const version = ++this.messagesVersion
      const append = Boolean(cursor && this.accountId === accountId && this.mailboxKey === mailboxKey && this.query === query)
      if (!append && (this.accountId !== accountId || this.mailboxKey !== mailboxKey || this.query !== query)) {
        this.messages = []
        this.nextCursor = null
        this.clearDetail()
      }
      this.accountId = accountId
      this.mailboxKey = mailboxKey
      this.query = query
      this.removedDuringLoad.clear()
      this.messagesLoading = true
      this.messagesLoadFailed = false
      try {
        const { data } = await api.get(`/mail/accounts/${accountId}/messages`, {
          params: { mailboxKey, ...(append ? { cursor } : {}), ...(query ? { query } : {}) }
        })
        if (
          version !== this.messagesVersion
          || this.accountId !== accountId
          || this.mailboxKey !== mailboxKey
          || this.query !== query
        ) return
        const items = list(data, 'messages').map(normalizeMessage).filter((item) => !this.removedDuringLoad.has(item.token))
        this.messages = append ? [...this.messages, ...items] : items
        this.nextCursor = data?.nextCursor ?? null
        return items
      } catch (error) {
        if (version === this.messagesVersion) this.messagesLoadFailed = true
        throw error
      } finally {
        if (version === this.messagesVersion) {
          this.messagesLoading = false
          this.removedDuringLoad.clear()
        }
      }
    },
    async fetchMessage(accountId, token) {
      const version = ++this.detailVersion
      this.detailLoading = true
      this.detailLoadFailed = false
      try {
        const { data } = await api.get(`/mail/accounts/${accountId}/messages/${encodeURIComponent(token)}`)
        if (version !== this.detailVersion || this.accountId !== accountId) return
        this.detail = normalizeMessage(data?.message || data)
        return this.detail
      } catch (error) {
        if (version === this.detailVersion) this.detailLoadFailed = true
        throw error
      } finally {
        if (version === this.detailVersion) this.detailLoading = false
      }
    },
    clearDetail() {
      this.detailVersion += 1
      this.detailLoading = false
      this.attachmentsLoading = false
      this.detailLoadFailed = false
      this.detail = null
    },
    async fetchAttachments(accountId, token, cursor) {
      const version = this.detailVersion
      this.attachmentsLoading = true
      try {
        const { data } = await api.get(`/mail/accounts/${accountId}/messages/${encodeURIComponent(token)}/attachments`, {
          params: { cursor }
        })
        if (version !== this.detailVersion || this.accountId !== accountId || this.detail?.token !== token) return
        this.detail.attachments.push(...normalizeMessage({ attachments: data.attachments }).attachments)
        this.detail.nextAttachmentCursor = data.nextAttachmentCursor ?? null
      } finally {
        if (version === this.detailVersion) this.attachmentsLoading = false
      }
    },
    async saveDraft(accountId, token, payload) {
      const path = `/mail/accounts/${accountId}/drafts${token ? `/${encodeURIComponent(token)}` : ''}`
      const body = multipart(payload, Boolean(token))
      const { data } = token
        ? await api.put(path, body)
        : await api.post(path, body)
      const draft = normalizeMessage(data?.draft || data?.message || data)
      if (this.accountId === accountId) this.detail = draft
      return draft
    },
    async deleteDraft(accountId, token, version = null) {
      return this.deleteMailItem('drafts', accountId, token, version)
    },
    async sendDraft(accountId, token, payload, idempotencyKey) {
      const { data } = await api.post(
        `/mail/accounts/${accountId}/drafts/${encodeURIComponent(token)}/send`,
        multipart(payload),
        { headers: { 'Idempotency-Key': idempotencyKey } }
      )
      this.removeConfirmed(accountId, token)
      return data
    },
    async sendMessage(accountId, payload, idempotencyKey) {
      return (await api.post(
        `/mail/accounts/${accountId}/messages/send`,
        multipart(payload),
        { headers: { 'Idempotency-Key': idempotencyKey } }
      )).data
    },
    async deleteMessage(accountId, token, version = null) {
      return this.deleteMailItem('messages', accountId, token, version)
    },
    async deleteMailItem(kind, accountId, token, version) {
      const key = removalKey(accountId, token)
      if (this.pendingRemovals.has(key)) return false
      this.pendingRemovals.add(key)
      try {
        const path = `/mail/accounts/${accountId}/${kind}/${encodeURIComponent(token)}`
        if (version) await api.delete(path, { params: { expectedVersion: version } })
        else await api.delete(path)
        this.removeConfirmed(accountId, token)
        return true
      } finally {
        this.pendingRemovals.delete(key)
      }
    },
    removeConfirmed(accountId, token) {
      if (this.accountId !== accountId) return
      if (this.messagesLoading) this.removedDuringLoad.add(token)
      this.messages = this.messages.filter((message) => message.token !== token)
      if (this.detail?.token === token) this.clearDetail()
    }
  }
})
