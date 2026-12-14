<template>
	<Dialog
		v-model="show"
		:options="{
			title: 'Cost per unit needed',
			actions: [{ label: 'Set stock', variant: 'solid', onClick: confirm }],
		}"
	>
		<div class="space-y-4">
			<p class="text-p-base text-ink-gray-7">
				ERPNext has no cost for <span class="font-medium text-ink-gray-9">{{ label }}</span> yet, so it
				cannot value a stock of {{ qty }}.
			</p>
			<FormControl
				v-model="cost"
				type="number"
				label="Cost per unit"
				description="What one unit cost you. ERPNext values the stock at this. 0 means this stock cost nothing."
				required
				@keydown.enter="confirm"
			/>
		</div>
	</Dialog>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { Dialog, FormControl, toast } from 'frappe-ui'
import { serverMessage } from '@/utils/aiSettings'

// framework#439: Set stock on an item ERPNext has no usable cost for asks for one here.
const props = defineProps<{
	label: string
	qty: number
	submit: (cost: number) => Promise<void>
}>()

const show = defineModel<boolean>({ required: true })
const cost = ref<string | number>('')
let sending = false

watch(show, (open) => {
	if (open) cost.value = ''
})

async function confirm() {
	if (sending) return
	if (cost.value === '' || Number(cost.value) < 0) {
		toast.error('Enter a cost of 0 or more')
		return
	}
	sending = true
	try {
		await props.submit(Number(cost.value))
		show.value = false
	} catch (error) {
		toast.error(serverMessage(error, 'Could not update stock'))
	} finally {
		sending = false
	}
}
</script>
