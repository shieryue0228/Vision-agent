import { reactive } from 'vue'

const key = 'vision-agent-access'
export const session = reactive({ token: sessionStorage.getItem(key) ?? '', user: null })

export function signIn({ access_token, user }) {
  sessionStorage.setItem(key, access_token)
  session.token = access_token
  session.user = user
}

export function signOut() {
  sessionStorage.removeItem(key)
  session.token = ''
  session.user = null
}
