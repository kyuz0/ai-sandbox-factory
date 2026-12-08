export type Value = string | boolean | string[];
export type Values = Record<string, Value>;
export interface Form {
	section: string;
	values: Values;
}
export interface ChoiceGroup {
	id: string;
	label: string;
	values: string[];
}
export interface Field {
	key: string;
	label: string;
	type: string;
	value: Value;
	choices?: [string, string][];
	groups?: ChoiceGroup[];
	help?: string;
	depends?: string;
	group?: string;
	visible_when?: Record<string, string>;
}
export interface Control {
	id: string;
	label: string;
	category: string;
	settings_revision?: string;
	fields: Field[];
	children?: Control[];
	help?: string;
	description?: string;
	status?: string;
	action?: string;
	groups?: {
		id: string;
		label: string;
		collapsed?: boolean;
		state_field?: string;
	}[];
}
export interface RequestSummary {
	id?: string;
	state?: string;
	attention?: boolean;
	label?: string;
	summary?: string[];
	status_label?: string;
}
export interface Sandbox {
	name: string;
	workspace: string;
	agent: string;
	profile: string;
	status: string;
	engine: string;
	creation?: string;
	error?: string;
	request: RequestSummary;
}
export interface Job {
	id: string;
	name: string;
	title: string;
	status: string;
	error?: string;
	created: number;
	completion?: string;
	recording_error?: string;
	dispatch_warning?: string;
	steps?: { id: string; label: string; status: string; error?: string }[];
}
export interface Inventory {
	sandboxes: Sandbox[];
	jobs: Job[];
	root: string;
	preview: string;
	capabilities: Record<string, boolean>;
}
export interface Draft {
	id: string;
	name: string;
	instance: string;
	revision: number;
	sections: Form[];
	updated: number;
}
export interface SettingsData {
	name: string;
	instance: string;
	revision: string;
	categories: { id: string; label: string }[];
	controls: Control[];
	drafts: Pick<Draft, "id" | "revision" | "instance" | "updated">[];
}
export interface Difference {
	label: string;
	before: Value;
	after: Value;
	choices?: [string, string][];
}
export interface ReviewGroup {
	id: string;
	label: string;
	changes?: Difference[];
	children?: ReviewGroup[];
}
export interface Review {
	id: string;
	title: string;
	notes: string[];
	runtime_effect: string;
	review_groups?: ReviewGroup[];
	groups?: ReviewGroup[];
	information?: string[];
}
