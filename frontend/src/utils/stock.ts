/** Set stock was refused because ERPNext holds no usable cost for the item (framework#439). */
export function isCostNeeded(error: unknown): boolean {
	return (error as { exc_type?: string } | null)?.exc_type === 'CostNeededError'
}
