import catalog from "../../browser_assets/settings-categories.json";

/** The terminal and browser consume the same category names and display order. */
export function creationCategories(agent: string) {
	type Category = { label: string; section: string; focus: string | null };
	const entries: Record<string, Category> = catalog.categories;
	const overrides: Record<string, Partial<Category>> = catalog.native_overrides;
	return (
		agent === "hermes" || agent === "opencode"
			? catalog[agent]
			: agent === "pi"
				? catalog.pi
				: catalog.native
	).map((id) => ({
		id,
		label:
			agent === "pi" || agent === "hermes" || agent === "opencode"
				? entries[id].label
				: overrides[id]?.label || entries[id].label,
	}));
}

export function orderCreationGroups<T extends { id: string; label: string }>(
	groups: T[],
	agent: string,
): T[] {
	const categories = creationCategories(agent);
	const positions = new Map(
		categories.map((category, index) => [category.id, index]),
	);
	const labels = new Map(
		categories.map((category) => [category.id, category.label]),
	);
	const position = (id: string) =>
		id === "identity" ? -1 : (positions.get(id) ?? categories.length);
	return groups
		.map((group) => ({ ...group, label: labels.get(group.id) || group.label }))
		.sort((left, right) => position(left.id) - position(right.id));
}

/** Keep the selected area visible when a side rail becomes a scrollable row. */
export function keepAreaVisible(button: HTMLButtonElement | null) {
	const rail = button?.parentElement;
	if (!rail || !button) return;
	function align(parent: HTMLElement, selected: HTMLElement) {
		if (parent.scrollWidth <= parent.clientWidth) return;
		const bounds = parent.getBoundingClientRect();
		const item = selected.getBoundingClientRect();
		if (item.left < bounds.left || item.right > bounds.right)
			parent.scrollLeft +=
				item.left - bounds.left - (bounds.width - item.width) / 2;
	}
	const observer = new ResizeObserver(() => align(rail, button));
	observer.observe(rail);
	align(rail, button);
	return () => observer.disconnect();
}
