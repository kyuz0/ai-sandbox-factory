export interface ActivityEvent {
	id: number;
	time: string;
	sandbox: string;
	agent: string;
	container: string;
	source: string;
	outcome: "allowed" | "denied" | "error" | "info";
	method: string;
	destination: string;
	status: number | null;
	duration_ms: number | null;
	bytes: number | null;
	request_id: string;
	detail: string;
	network_mode: string;
}
export interface ActivitySandbox {
	name: string;
	agent: string;
	status: string;
	network_mode: string;
}
export interface ActivitySource {
	id: string;
	label: string;
}
export interface ActivitySnapshot {
	events: ActivityEvent[];
	seq: number;
	max_events: number;
	sandboxes: ActivitySandbox[];
	unrestricted: string[];
	sources: ActivitySource[];
	errors: string[];
	active_streams: number;
}
export interface FolderGrant {
	source: string;
	name: string;
	read_only: boolean;
}
export type RowScalar = string | boolean | number;
export type SettingsRow = Record<string, RowScalar>;
export type Value =
	string | boolean | number | string[] | FolderGrant[] | SettingsRow[];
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
export interface RowColumn {
	key: string;
	label: string;
	type: string;
	default?: RowScalar;
	choices?: [string, string][];
	advanced?: boolean;
	placeholder?: string;
	visible_when?: Record<string, string>;
	inferred_hosts?: Record<string, string>;
}
export interface Field {
	microphone_test?: boolean;
	key: string;
	label: string;
	type: string;
	value: Value;
	choices?: [string, string][];
	groups?: ChoiceGroup[];
	help?: string;
	depends?: string;
	group?: string;
	browse?: { within?: string; mode?: "file" };
	row_kind?: string;
	columns?: RowColumn[];
	add_label?: string;
	row_label?: string;
	secret?: boolean;
	private?: boolean;
	visible_when?: Record<string, string>;
}
export interface Control {
	compatible?: boolean;
	id: string;
	label: string;
	category: string;
	settings_revision?: string;
	embedding_providers?: string[];
	fields: Field[];
	children?: Control[];
	help?: string;
	description?: string;
	status?: string;
	action?: string;
	action_label?: string;
	folder?: string;
	profile_name?: string;
	services?: string[];
	facts?: { label: string; value: string }[];
	groups?: {
		id: string;
		label: string;
		collapsed?: boolean;
		state_field?: string;
	}[];
	prompt_previews?: Record<string, { name: string; text: string }>;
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
	library_updates?: number;
	gateway_down?: boolean;
	creation_instance?: string;
	name: string;
	instance?: string;
	default_client?: "pi" | "browser";
	choose_model?: boolean;
	client_error?: string;
	client_busy?: boolean;
	workspace: string;
	agent: string;
	profile: string;
	status: string;
	engine: string;
	creation?: string;
	error?: string;
	request: RequestSummary;
}
export type CreationFollowup =
	"ssh-generate" | "ssh-import" | "models" | "primary-login" | "open";
export interface Job {
	creation_instance?: string;
	creation_client?: "browser" | "pi";
	creation_followups?: CreationFollowup[];
	transfer_result?: {
		path: string;
		sha256?: string;
		count?: number | null;
		added?: number;
		skipped?: number;
		notices?: string[];
	};
	invocation?: string;
	skill_discovery?: string;
	skill_discovery_error?: string;
	id: string;
	name: string;
	title: string;
	status: string;
	error?: string;
	created: number;
	updated?: number;
	output?: string;
	editor_ready?: boolean;
	completion?: string;
	recording_error?: string;
	dispatch_warning?: string;
	kind?: string;
	package_install?: boolean;
	cancel_requested?: boolean;
	cancel_status?: string;
	progress?: { current: number; total: number; label: string };
	decision?: string;
	request_id?: string;
	delivery?: string;
	delivery_error?: string;
	request_state?: string;
	steps?: { id: string; label: string; status: string; error?: string }[];
}
export interface LibraryItem {
	kind: "profile" | "provider" | "skill";
	key: string;
	name: string;
	sources: {
		state: string;
		label: string;
		checked: number | null;
		success: number | null;
		stale: boolean;
	}[];
	installed: string[];
	different: string[];
	protected: string[];
	available: boolean;
}
export interface Inventory {
	library?: {
		hours?: number;
		items: LibraryItem[];
		checking: boolean;
		error: string;
	};
	setup_issues?: string[];
	setup_platform?: "macos" | "windows" | "linux";
	sandboxes: Sandbox[];
	jobs: Job[];
	root: string;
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
	sign_in?: { label: string; can_copy: boolean };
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
	file_diff?: string;
}
export interface Review {
	id: string;
	title: string;
	notes: string[];
	runtime_effect: string;
	review_groups?: ReviewGroup[];
	groups?: ReviewGroup[];
	information?: string[];
	can_apply?: boolean;
}

export interface RequestGroup {
	id?: string;
	label: string;
	summary: string[];
}
export interface RequestStatus {
	name: string;
	id?: string;
	state: string;
	status_label: string;
	reason: string;
	summary?: string[];
	groups?: RequestGroup[];
	host_error?: string;
}
export interface RequestReview {
	id: string;
	name: string;
	instance: string;
	request_id: string;
	ready: boolean;
	reason: string;
	summary: string[];
	groups?: RequestGroup[];
	notes: string[];
	information?: string[];
	approve_label?: string;
	message?: string;
}
