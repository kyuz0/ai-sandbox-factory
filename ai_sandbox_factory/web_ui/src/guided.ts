import { equal, flatten } from "./forms";
import type { Control, Value, Values } from "./types";

export type Step = "workspace" | "model" | "access";
export interface GuidedRow {
	label: string;
	value: string;
	step: Step | "expert" | null;
}
export interface SavedSetup {
	name: string;
	agent: string;
	ports: string;
	preset: string;
	approval: string;
}
export interface Simple {
	scratch?: { actions: string[]; supported: boolean; hint: string };
	prompt?: Control;
	values: Values;
	controls: Control[];
	workspace_root: string;
	presets: { id: string; label: string; groups: string[] }[];
	saved: SavedSetup[];
}
export type Edits = Record<string, Values>;
export const usesModel = (agent: Value) =>
	["pi", "hermes", "opencode"].includes(String(agent));
export const effective = (
	control: Control | undefined,
	edits: Edits,
	key: string,
) =>
	control &&
	(edits[control.id]?.[key] ??
		control.fields.find((f) => f.key === key)?.value);

export function folderName(path: string) {
	return (path.replace(/\/+$/, "").split("/").pop() || "")
		.toLowerCase()
		.replace(/[^a-z0-9]+/g, "-")
		.replace(/^-|-$/g, "");
}

export function suggestion(root: string, name: Value) {
	return name && /^[a-z0-9][a-z0-9-]*$/.test(String(name))
		? `${root}/${name}`
		: "";
}

// Manual paths and existing projects never follow subsequent name edits.
export function workspaceChange(
	values: Values,
	root: string,
	key: string,
	value: Value,
	manual: ReadonlySet<string>,
): Values {
	const next: Values = { [key]: value };
	if (key === "name" && values.mkdir && !manual.has("workspace"))
		next.workspace = suggestion(root, value);
	if (key === "workspace" && !manual.has("name"))
		next.name = folderName(String(value));
	return next;
}

export function accessPreset(
	simple: Simple,
	controls: Control[],
	edits: Edits,
) {
	const groups = effective(
		controls.find((c) => c.id === "destinations"),
		edits,
		"website_groups",
	);
	return simple.presets.find((p) => !!groups && equal(groups, p.groups));
}

// Derive checks from the stored grant, including older setups that used
// a single Developer choice for the union of both lists.
export function websiteLists(simple: Simple, selected: string[]) {
	return simple.presets
		.filter(({ id }) => id === "news" || id === "developer")
		.map(({ id, label, groups }) => {
			const previous = simple.presets.find((p) => p.id === `${id}-previous`);
			const checked =
				groups.every((group) => selected.includes(group)) ||
				!!previous?.groups.every((group) => selected.includes(group));
			const next = checked
				? selected.filter((group) => !groups.includes(group))
				: [...new Set([...selected, ...groups])];
			return { id, label, checked, next };
		});
}

// Search toggles from other agents stay in the same draft. Clearing all
// website access must also turn those off if the user switches back.
export function withoutWebsiteSearch(edits: Edits): Edits {
	const next = { ...edits };
	for (const [section, fields] of Object.entries(edits)) {
		if (!section.endsWith("-search")) continue;
		const key =
			section === "web-search"
				? "enabled"
				: section.replace(/-search$/, "_web_search");
		if (fields[key] === true) next[section] = { ...fields, [key]: false };
	}
	return next;
}

export function providers(controls: Control[]) {
	return flatten(controls).filter(
		(c) => c.id.startsWith("hosted:") || c.id.startsWith("model-provider:"),
	);
}

export function activeProviders(controls: Control[], edits: Edits) {
	return providers(controls).filter((c) => effective(c, edits, "enabled"));
}

export function compatible(provider: Control, agent: Value) {
	return (
		provider.compatible !== false &&
		(agent === "pi" || provider.id !== "hosted:amazon-bedrock")
	);
}

// Clean Pi and Hermes setups expose the same Exa option but use different server revisions.
export function searchRevision(controls: Control[], edits: Edits) {
	const search = edits["web-search"];
	const revision = controls.find(
		(c) => c.id === "web-search",
	)?.settings_revision;
	if (
		!revision ||
		!search ||
		revision === search.settings_revision ||
		Object.keys(search).some(
			(k) => k !== "settings_revision" && k !== "enabled",
		)
	)
		return edits;
	return { ...edits, "web-search": { ...search, settings_revision: revision } };
}

export function canGuide(
	values: Values,
	simple: Simple,
	controls: Control[],
	edits: Edits,
) {
	const enabled = activeProviders(controls, edits);
	const ports = String(values.local_model_ports || "");
	const network = controls.find((c) => c.id === "destinations");
	const web = controls.find((c) => c.id === "web-search");
	const approval = controls.find((c) => c.id === "approval-settings");
	if (
		enabled.length + Number(!!ports) > 1 ||
		(ports && !/^\d+$/.test(ports)) ||
		enabled.some((c) => !compatible(c, values.primary_agent))
	)
		return "Keep Expert for multiple model connections or an advanced provider. To use Simple, choose one compatible connection.";
	if (
		!accessPreset(simple, controls, edits) ||
		effective(network, edits, "allowlist")
	)
		return "Keep Expert for custom website groups or additional destinations. Simple uses preset website lists.";
	if (
		web &&
		(effective(web, edits, "search_mode") !== "exa" ||
			Object.keys(edits).some((s) => s.startsWith("search-provider:")) ||
			effective(web, edits, "hermes_read_pages"))
	)
		return "Keep Expert for custom search settings. Simple offers optional Exa search.";
	if (effective(approval, edits, "approval") === "off")
		return "Keep Expert for YOLO. To use Simple, turn approvals back on.";
	return "";
}

export const clearedModel = {
	local_model_ports: "",
	local_chat_port: "",
	local_chat_model: "",
};
export type Model = { id: string; name: string; port: number; stale?: boolean };
export interface Discovery {
	models: Model[];
	errors: { port: number; message: string; needs_key: boolean }[];
}

// Keep stale rows for reference, but only a fresh match may restore the port grant.
export function refreshModels(
	previous: Discovery | null,
	current: Discovery | null,
	values: Values,
) {
	const failures = new Set(current?.errors.map((issue) => issue.port));
	const stale = (previous?.models || [])
		.filter((model) => !current || failures.has(model.port))
		.map((model) => ({ ...model, stale: true }));
	const match = current?.models.find(
		(m) =>
			m.id === values.local_chat_model &&
			String(m.port) === values.local_chat_port,
	);
	return {
		result: {
			models: [...(current?.models || []), ...stale],
			errors: current?.errors || [],
		},
		grant: values.local_chat_model
			? String(match?.port || "")
			: values.local_model_ports,
	};
}

export function chosenModel(port: number, id: string) {
	return {
		local_model_ports: String(port),
		local_chat_port: id ? String(port) : "",
		local_chat_model: id,
	};
}
export function modelIssue(
	values: Values,
	controls: Control[],
	edits: Edits,
): string {
	if (!usesModel(values.primary_agent)) return "";
	const hosted = values.simple_source === "hosted";
	const remote = hosted || values.simple_source === "plugin";
	let recipient: Control | undefined;
	if (remote) {
		const active = activeProviders(controls, edits);
		if (active.length !== 1) return "Choose a model provider to continue.";
		recipient = active[0];
		if (
			!compatible(recipient, values.primary_agent) ||
			recipient.id.startsWith("hosted:") !== hosted
		)
			return "This connection is incompatible with the selected agent. Choose another provider or switch back to the original agent.";
	} else {
		if (values.local_chat_model && !values.local_model_ports)
			return "Run Find models again to confirm your previous choice, or choose another model.";
		recipient = controls.find(
			(c) => c.id === `local-key:${values.local_model_ports}`,
		);
		if (
			!values.local_model_ports ||
			((!values.local_chat_model ||
				values.local_chat_port !== values.local_model_ports) &&
				(!recipient || effective(recipient, edits, "credential") === "later"))
		)
			return "Enter a port, use Find models and select a chat model. If the server requires a key, add it here.";
	}
	if (!recipient) return "";
	if (effective(recipient, edits, "method") === "iam")
		return effective(recipient, edits, "access_key") &&
			effective(recipient, edits, "secret_key")
			? ""
			: "Enter both AWS access keys to continue.";
	if (
		effective(recipient, edits, "credential") === "enter" &&
		!effective(recipient, edits, "key")
	)
		return "Enter the API key for the selected connection or choose a saved key.";
	return "";
}
