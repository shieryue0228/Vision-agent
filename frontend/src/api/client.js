import axios from 'axios'
import { session, signOut } from '../stores/session.js'

export const baseURL = (import.meta.env.VITE_API_BASE_URL ?? '').replace(/\/$/, '')
const http = axios.create({ baseURL, timeout: 30000 })

http.interceptors.request.use((config) => {
  if (session.token) config.headers.Authorization = `Bearer ${session.token}`
  return config
})

http.interceptors.response.use(
  (response) => response.config.responseType === 'blob' ? response.data : response.data.data,
  (error) => {
    if (error.response?.status === 401 && session.token) signOut()
    return Promise.reject(new Error(error.response?.data?.message || (
      error.code === 'ECONNABORTED' ? '请求超时，请稍后刷新状态' : '无法完成请求，请检查服务连接'
    )))
  },
)

function upload(url, file, options = {}) {
  const form = new FormData()
  form.append('file', file)
  return http.post(url, form, options)
}

export const api = {
  register: (body) => http.post('/api/auth/register', body),
  login: (body) => http.post('/api/auth/login', body),
  me: () => http.get('/api/auth/me'),
  assets: (params) => http.get('/api/assets', { params }),
  uploadAsset: (file, onUploadProgress) => upload('/api/assets/upload', file, { onUploadProgress }),
  deleteAsset: (id) => http.delete(`/api/assets/${id}`),
  asset: (id) => http.get(`/api/assets/${id}`),
  blob: (url, signal) => http.get(url, { responseType: 'blob', signal }),
  conversations: (params) => http.get('/api/ai/conversations', { params }),
  newConversation: () => http.post('/api/ai/conversations', {}),
  messages: (id, params) => http.get(`/api/ai/conversations/${id}/messages`, { params }),
  deleteConversation: (id) => http.delete(`/api/ai/conversations/${id}`),
  activeRun: (id) => http.get(`/api/ai/conversations/${id}/active-run`),
  cancelRun: (id) => http.post(`/api/ai/runs/${id}/cancel`),
  documents: (params) => http.get('/api/knowledge/documents', { params }),
  uploadDocument: (file, onUploadProgress) => upload('/api/knowledge/documents/upload', file,
    { onUploadProgress, timeout: 300000 }),
  deleteDocument: (id) => http.delete(`/api/knowledge/documents/${id}`),
}
export const assetRelations = (id) => http.get(`/api/assets/${id}/related`)
