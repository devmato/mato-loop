import { defineStore } from 'pinia'
import { api } from 'src/boot/axios'

export const useRelayStore = defineStore('relay', {
  actions: {
    async fetchStatus() {
      const { data } = await api.get('/relay')
      return data
    },
    async pair(publicUrl, code, config) {
      const { data } = await api.post('/relay/pair', { publicUrl, code, config })
      return data
    },
    async saveConfig(config) {
      const { data } = await api.put('/relay/config', config)
      return data
    },
    async test() {
      const { data } = await api.post('/relay/test')
      return data
    },
    async disconnect(localOnly = false) {
      const { data } = await api.delete(localOnly ? '/relay/pair?localOnly=true' : '/relay/pair')
      return data
    }
  }
})
