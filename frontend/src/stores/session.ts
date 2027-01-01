import { computed, reactive } from 'vue'
import { call } from 'frappe-ui'

const cookie = (name: string): string | null => {
	const pair = document.cookie.split('; ').find((c) => c.startsWith(`${name}=`))
	return pair ? decodeURIComponent(pair.slice(name.length + 1).replace(/\+/g, ' ')) : null
}

const sessionUser = () => {
	const user = cookie('user_id')
	return user === 'Guest' ? null : user
}

// A user created after the frappe sync is named by a random hash, so the id is not
// something to show a person; Frappe sets the full_name cookie at login (framework#468).
const sessionLabel = () => cookie('full_name') || sessionUser()

export const session = reactive({
	user: sessionUser(),
	label: sessionLabel(),
	isLoggedIn: computed((): boolean => !!session.user),
	async logout() {
		await call('logout')
		window.location.href = '/login'
	},
})
