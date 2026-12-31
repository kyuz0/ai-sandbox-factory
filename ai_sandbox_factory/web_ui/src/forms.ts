import type {
	Control,
	Field,
	FolderGrant,
	Form,
	SettingsRow,
	Value,
	Values,
} from "./types";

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
export const settingsRows = (value: Value): value is SettingsRow[] =>
	Array.isArray(value) &&
	value.every(
		(row) =>
			typeof row === "object" &&
			row !== null &&
			Object.values(row).every((item) =>
				["string", "boolean", "number"].includes(typeof item),
			),
	);
const stringArray = (value: Value): value is string[] =>
	Array.isArray(value) && value.every((item) => typeof item === "string");

export const editable = (field: Field): boolean =>
	!field.secret &&
	!field.private &&
	(["checkbox", "text", "textarea", "select", "multi", "scratch_vm"].includes(
		field.type,
	) ||
		(field.type === "rows" &&
			(field.row_kind === "folders" || Boolean(field.columns?.length))));

/** Short, non-secret current values for collapsed configuration groups. */
export function groupSummary(fields: Field[], values: Values): string {
	const current = Object.fromEntries(
		fields.map((field) => [field.key, values[field.key] ?? field.value]),
	);
	return (
		fields
			.filter(
				(field) =>
					!field.secret &&
					!field.private &&
					(() => {
						let dependency = field.depends;
						const visited = new Set<string>();
						while (dependency) {
							if (!current[dependency] || visited.has(dependency)) return false;
							visited.add(dependency);
							dependency = fields.find(
								(item) => item.key === dependency,
							)?.depends;
						}
						return true;
					})() &&
					Object.entries(field.visible_when || {}).every(
						([key, value]) => (current[key] ?? values[key]) === value,
					),
			)
			.map((field) => {
				const value = values[field.key] ?? field.value;
				if (field.type === "scratch_vm")
					return typeof value === "object" && "allow" in value && value.enabled
						? `Scratch VM: ${value.allow.join(", ") || "Ask each time"}`
						: "";
				if (field.type === "checkbox")
					return `${field.label}: ${value ? "On" : "Off"}`;
				if (Array.isArray(value))
					return value.length ? `${field.label}: ${value.length}` : "";
				if (!value) return "";
				if (field.type === "select")
					return (
						field.choices?.find(([, key]) => key === value)?.[0] ||
						"Saved selection"
					);
				if (field.type === "textarea") return `${field.label}: set`;
				return ["name", "workspace", "memory", "local_model_ports"].includes(
					field.key,
				)
					? String(value)
					: `${field.label}: set`;
			})
			.filter(Boolean)
			.join(" · ") || "Not configured"
	);
}
export function flatten(controls: Control[]): Control[] {
	return controls.flatMap((control) => [
		control,
		...flatten(control.children || []),
	]);
}
export function equal(a: Value, b: Value): boolean {
	const normalized = (value: Value) =>
		typeof value === "object" && "allow" in value
			? [
					value.enabled,
					value.allow,
					String(value.cpus),
					String(value.memory_gib),
					String(value.disk_gib),
					value.internet,
					String(value.ports).replaceAll(" ", ""),
					value.auto_network,
				]
			: stringArray(value)
				? [...value].sort()
				: folderRows(value)
					? value.map((row) => [row.source, row.name, row.read_only])
					: settingsRows(value)
						? value.map((row) =>
								Object.entries(row).sort(([a], [b]) => a.localeCompare(b)),
							)
						: value;
	return JSON.stringify(normalized(a)) === JSON.stringify(normalized(b));
}
export function changedForms(
	controls: Control[],
	edits: Record<string, Values>,
): Form[] {
	return flatten(controls).flatMap((control) => {
		if (control.action === "discover-skills") {
			const values = edits[control.id];
			return values &&
				Object.values(values).some((v) =>
					Array.isArray(v) ? v.length : Boolean(v),
				)
				? [{ section: control.id, values }]
				: [];
		}
		if (control.id === "profile") {
			const operation = edits.profile?.operation;
			if (!operation) return [];
			const values: Values = { operation };
			if (operation === "profile-fork") {
				values.destination =
					edits.profile?.destination ??
					control.fields.find((field) => field.key === "destination")?.value ??
					"";
			}
			return [{ section: control.id, values }];
		}
		const values = Object.fromEntries(
			control.fields
				.filter(
					(field) =>
						editable(field) &&
						edits[control.id]?.[field.key] !== undefined &&
						(!equal(edits[control.id][field.key], field.value) ||
							(control.action === "add-search-provider" &&
								field.key === "included" &&
								edits[control.id][field.key] === true)),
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

/** Persist only the public provider choice for a key entered in this tab. */
export function withSearchKeyForms(
	controls: Control[],
	forms: Form[],
	providers: string[],
): Form[] {
	const result = forms.map((form) => ({ ...form, values: { ...form.values } }));
	for (const provider of providers) {
		const section = `search-provider:${provider}`;
		const control = flatten(controls).find((row) => row.id === section);
		if (!control?.fields.some((field) => field.key === "api_key")) continue;
		const form = result.find((row) => row.section === section);
		if (form) {
			form.values = { included: true, ...form.values };
		} else {
			result.push({
				section,
				values: {
					included: true,
					settings_revision: control.settings_revision || "",
				},
			});
		}
	}
	return result;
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
