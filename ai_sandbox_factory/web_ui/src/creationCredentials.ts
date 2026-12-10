import type { Control, Values } from "./types";

// Each recipient keeps its unsubmitted values until the user clears or leaves the form.
export type CreationPrivateFields = Record<string, Record<string, string>>;
type Input = string | Record<string, string>;

function current(control: Control, edits: Values): Values {
	return {
		...Object.fromEntries(control.fields.map((f) => [f.key, f.value])),
		...edits,
	};
}

function scope(control: Control, edits: Values): string {
	const values = current(control, edits);
	const route = control.fields.filter(
		(field) =>
			[
				"credential",
				"method",
				"region",
				"endpoint",
				"source",
				"address",
				"port",
			].includes(field.key) || field.key.startsWith("setting:"),
	);
	return JSON.stringify([
		control.id,
		control.settings_revision,
		route.map((field) => [field.key, values[field.key]]),
	]);
}

export function enterCreationCredential(
	fields: CreationPrivateFields,
	control: Control,
	edits: Values,
	key: string,
	value: string,
): CreationPrivateFields {
	const recipient = scope(control, edits);
	const next = { ...fields[recipient] };
	if (value) next[key] = value;
	else delete next[key];
	const all = { ...fields };
	if (Object.keys(next).length) all[recipient] = next;
	else delete all[recipient];
	return all;
}

export function displayedCreationCredentials(
	fields: CreationPrivateFields,
	control: Control,
	edits: Values,
): Record<string, string> {
	const record = fields[scope(control, edits)];
	if (!record) return {};
	const effective = current(control, edits);
	if (effective.enabled === false || effective.slack === false) return {};
	const result: Record<string, string> = {};
	for (const field of control.fields) {
		if (!field.secret || !record[field.key]) continue;
		if (field.depends && !effective[field.depends]) continue;
		if (
			Object.entries(field.visible_when || {}).some(
				([name, expected]) => effective[name] !== expected,
			)
		)
			continue;
		result[field.key] = record[field.key];
	}
	return result;
}

export function creationCredentialPayload(
	fields: CreationPrivateFields,
	controls: Control[],
	edits: Record<string, Values>,
): Record<string, Record<string, Input>> {
	const payload: Record<string, Record<string, Input>> = {};
	function add(group: string, target: string, input: Input) {
		payload[group] ??= {};
		payload[group][target] = input;
	}
	for (const control of controls) {
		const secret = displayedCreationCredentials(
			fields,
			control,
			edits[control.id] || {},
		);
		if (!Object.keys(secret).length) continue;
		const [kind, target] = control.id.split(":");
		switch (kind) {
			case "hosted":
				add("hosted", target, secret.key || secret);
				break;
			case "local-key":
				add("local_model_keys", target, secret.key);
				break;
			case "model-provider":
				add(
					control.fields.some((f) => f.key === "label")
						? "provider_credentials"
						: "provider_keys",
					target,
					secret.key,
				);
				break;
			case "connector":
				add("connector_tokens", target, secret.token);
				break;
			case "repository-key":
				add("repository_tokens", target, secret.token);
				break;
			case "communications":
				for (const [name, token] of Object.entries(secret))
					add("communication_keys", name, token);
				break;
			case "editor-connection":
				for (const [name, value] of Object.entries(secret))
					add(name === "password" ? "editor" : "editor_tls", name, value);
				break;
		}
	}
	return payload;
}
