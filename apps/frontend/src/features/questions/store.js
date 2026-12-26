import { defineStore } from 'pinia'
import { useInAppNotificationStore } from 'stores/in-app-notifications'
import { api } from 'src/boot/axios'
import { queueRefresh, waitForRefresh } from 'src/utils/queued-refresh'
import { reconcileApiRows } from 'src/utils/api-snapshot'
import { errorDescriptor } from 'src/utils/api-errors'

const TERMINAL_ANSWER_ERRORS = new Set([
  'question.runInactive',
  'question.alreadyAnswered',
  'question.notFound'
])

export const useQuestionStore = defineStore('questions', {
  state: () => ({
    pending: [],
    submittingId: null,
    drafts: {},
    loading: false,
    loaded: false,
    loadFailed: false,
    revision: 0
  }),
  getters: {
    forSession: (state) => (sessionId) => state.pending.filter((item) => item.sessionId === sessionId)
  },
  actions: {
    ensurePending() {
      if (this.loading) return waitForRefresh(this)
      return this.loaded && !this.loadFailed ? Promise.resolve() : this.fetchPending()
    },
    async fetchPending(config = {}) {
      return queueRefresh(this, config, async (revision) => {
        this.loading = true
        this.loadFailed = false
        try {
          const { data } = await api.get('/questions/pending', { timeout: 30_000, ...config })
          if (revision !== this.revision || !Array.isArray(data)) return
          this.pending = reconcileApiRows(this.pending, data)
          this.loaded = true
          const pendingIds = new Set(this.pending.map((item) => item.id))
          for (const id of Object.keys(this.drafts)) {
            if (!pendingIds.has(id)) delete this.drafts[id]
          }
        } catch (error) {
          if (revision === this.revision) this.loadFailed = true
          throw error
        } finally {
          if (revision === this.revision) this.loading = false
        }
      })
    },
    add(question) {
      if (this.pending.some((item) => item.id === question.id)) return
      this.revision += 1
      this.pending.push(question)
      this.loading = false
      this.loaded = true
      this.loadFailed = false
    },
    ensureDraft(request) {
      if (!this.drafts[request.id]) {
        this.drafts[request.id] = {
          index: 0,
          answers: Object.fromEntries(request.questions.map((question) => [question.id, []])),
          custom: {},
          customOn: {},
          skipped: {},
          saveVariables: Object.fromEntries(request.questions
            .filter((question) => question.allow_personal_variable_save === true)
            .map(({ id }) => [id, { enabled: false, name: id, description: '', secret: true }])
          ),
          rememberForSession: Object.fromEntries(
            request.questions.filter((question) => question.one_time === true).map((question) => [question.id, false])
          )
        }
      }
      return this.drafts[request.id]
    },
    resolve(id) {
      this.revision += 1
      this.pending = this.pending.filter((item) => item.id !== id)
      delete this.drafts[id]
      useInAppNotificationStore().resolveRequest('question.requested', id)
    },
    async answer(id, answers, rememberForSession = [], skippedQuestionIds = [], saveVariables = {}) {
      this.submittingId = id
      try {
        await api.post(`/questions/${id}/answers`, {
          answers,
          ...(rememberForSession.length ? { remember_for_session: rememberForSession } : {}),
          ...(skippedQuestionIds.length ? { skipped_question_ids: skippedQuestionIds } : {}),
          ...(Object.keys(saveVariables).length ? { save_variables: saveVariables } : {})
        })
        this.resolve(id)
      } catch (error) {
        if (TERMINAL_ANSWER_ERRORS.has(errorDescriptor(error)?.code)) {
          await this.fetchPending()
        }
        throw error
      } finally {
        this.submittingId = null
      }
    },
    async reject(id) {
      this.submittingId = id
      try {
        await api.post(`/questions/${id}/reject`)
        this.resolve(id)
      } catch (error) {
        if (TERMINAL_ANSWER_ERRORS.has(errorDescriptor(error)?.code)) {
          await this.fetchPending()
        }
        throw error
      } finally {
        this.submittingId = null
      }
    }
  }
})
