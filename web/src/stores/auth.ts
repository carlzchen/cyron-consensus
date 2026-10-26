// Planner-owned auth store.
import { defineStore } from 'pinia'
import { api, getToken, setToken, type Schemas } from '@/api/client'

export const useAuth = defineStore('auth', {
  state: () => ({ me: null as Schemas['Me'] | null, token: getToken() }),
  getters: {
    loggedIn: (s) => !!s.token,
    role: (s) => s.me?.role ?? null,
    isAdmin: (s) => s.me?.role === 'admin',
    isPm: (s) => s.me?.role === 'pm' || s.me?.role === 'admin',
  },
  actions: {
    async login(username: string, password: string) {
      const r = await api.post<Schemas['TokenResponse']>('/auth/login', { username, password })
      setToken(r.access_token)
      this.token = r.access_token
      this.me = r.user
    },
    async loadMe() {
      if (!this.token) return
      this.me = await api.get<Schemas['Me']>('/me')
    },
    logout() {
      setToken(null)
      this.token = null
      this.me = null
    },
  },
})
