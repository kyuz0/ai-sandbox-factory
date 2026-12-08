import type { Control, Field, FolderGrant, Form, Value, Values } from "./types";

export const folderRows = (value: Value): value is FolderGrant[] =>
	Array.isArray(value) &&
	value.every(
		(item) =>
			typeof item === "object" &&
			item !== null &&
			typeof item.source === "string" &&
			typeof item.name === "string" &&
			typeof item.read_only === "boolean",
	);
const stringArray = (value: Value): value is string[] =>
	Array.isArray(value) && value.every((item) => typeof item === "string");

export const editable = (field: Field): boolean =>
	!field.secret &&
	!field.private &&
	(["checkbox", "text", "textarea", "select", "multi"].includes(field.type) ||
		(field.type === "rows" &&
			field.key === "extra_folders" &&
			field.row_kind === "folders"));
export function flatten(controls: Control[]): Control[] {
	return controls.flatMap((control) => [
		control,
		...flatten(control.children || []),
	]);
}
export function equal(a: Value, b: Value): boolean {
	const normalized = (value: Value) =>
		stringArray(value)
			? [...value].sort()
			: folderRows(value)
				? value.map((row) => [row.source, row.name, row.read_only])
				: value;
	return JSON.stringify(normalized(a)) === JSON.stringify(normalized(b));
}
export function changedForms(
	controls: Control[],
	edits: Record<string, Values>,
): Form[] {
	return flatten(controls).flatMap((control) => {
		const values = Object.fromEntries(
			control.fields
				.filter(
					(field) =>
						editable(field) &&
						edits[control.id]?.[field.key] !== undefined &&
						!equal(edits[control.id][field.key], field.value),
				)
				.map((field) => [field.key, edits[control.id][field.key]]),
		);
		if (Object.keys(values).length && control.settings_revision !== undefined) {
			values.settings_revision =
				edits[control.id]?.settings_revision ?? control.settings_revision;
		}
		return Object.keys(values).length ? [{ section: control.id, values }] : [];
	});
}
export function changedCategories(
	controls: Control[],
	forms: Form[],
): Set<string> {
	const lookup = new Map(
		flatten(controls).map((control) => [control.id, control.category]),
	);
	return new Set(forms.map((form) => lookup.get(form.section) || ""));
}
export function selectedMembers(
	values: string[],
	members: string[],
	selected: boolean,
): string[] {
	const next = new Set(values);
	for (const value of members) {
		if (selected) next.add(value);
		else next.delete(value);
	}
	return [...next];
}
export function display(
	value: Value | undefined,
	choices?: [string, string][],
): string {
	if (typeof value === "boolean") return value ? "On" : "Off";
	if (value !== undefined && folderRows(value))
		return (
			value
				.map(
					(row) =>
						`${row.source} → /mnt/${row.name} · ${row.read_only ? "read-only" : "read and write"}`,
				)
				.join("\n") || "None"
		);
	const label = (item: string) =>
		choices?.find(([, key]) => key === item)?.[0] || item;
	return Array.isArray(value)
		? (value as string[]).map(label).join(", ") || "None"
		: typeof value === "string"
			? label(value).trim() || "Not set"
			: "Not set";
}
