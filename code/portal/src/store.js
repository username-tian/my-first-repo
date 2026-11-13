import { reactive } from 'vue'
import { api } from './api'

const store = reactive({
  user: JSON.parse(localStorage.getItem('hanhai_user') || 'null'),
  async loadMe() {
    this.user = await api('/api/me')
    localStorage.setItem('hanhai_user', JSON.stringify(this.user))
  },
  logout() {
    localStorage.removeItem('hanhai_user')
    localStorage.removeItem('hanhai_token')
    location.href = '/login'
  }
})
export default store
