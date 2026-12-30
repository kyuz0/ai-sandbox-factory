interface Session {
	token: string;
	root: string;
	build: string;
}
const key = "factory-manager-session-v1";
export interface LibrarySubmission {
	body: { review: string; invocation: string; confirmation: string };
	title: string;
}
export interface OpenSubmission {
	name: string;
	target?: BrowserOpenTarget;
	body: {
		review: string;
		instance: string;
		invocation: string;
		confirmation: "";
	};
}
export interface BrowserOpenTarget {
	action: "open-browser";
	instance: string;
}
function openStorageKey(name: string, target?: BrowserOpenTarget): string {
	if (!session) throw new Error("Pair this browser before opening a sandbox.");
	if (
		target &&
		(target.action !== "open-browser" ||
			!/^[a-f0-9]{32}$/.test(target.instance))
	)
		throw new Error(
			"Choose a current sandbox instance before opening its browser editor.",
		);
	return `factory-manager-open-v1:${session.root}:${encodeURIComponent(name)}${target ? `:${target.action}:${target.instance}` : ""}`;
}
export function readOpenSubmission(
	name: string,
	target?: BrowserOpenTarget,
): OpenSubmission | null {
	const raw = sessionStorage.getItem(openStorageKey(name, target));
	if (!raw) return null;
	let value: OpenSubmission;
	try {
		value = JSON.parse(raw);
	} catch {
		throw new Error(
			"The saved Open receipt is unreadable. Check Jobs; it has been kept so an uncertain operation is not repeated.",
		);
	}
	if (
		!value ||
		value.name !== name ||
		!value.body ||
		(value.target !== undefined && !target) ||
		value.target?.action !== target?.action ||
		value.target?.instance !== target?.instance ||
		(target && value.body.instance !== target.instance) ||
		value.body.confirmation !== "" ||
		![value.body.review, value.body.instance, value.body.invocation].every(
			(id) => typeof id === "string" && /^[a-f0-9]{32}$/.test(id),
		)
	)
		throw new Error(
			"The saved Open receipt is invalid. Check Jobs; the receipt has been kept.",
		);
	return value;
}
export function saveOpenSubmission(value: OpenSubmission): void {
	sessionStorage.setItem(
		openStorageKey(value.name, value.target),
		JSON.stringify(value),
	);
}
export function clearOpenSubmission(value: OpenSubmission): void {
	if (
		readOpenSubmission(value.name, value.target)?.body.invocation ===
		value.body.invocation
	)
		sessionStorage.removeItem(openStorageKey(value.name, value.target));
}
export interface CreationSubmission {
	name: string;
	body: { review: string; invocation: string };
}

function creationStorageKey() {
	if (!session) throw new Error("Pair this browser before creating a sandbox.");
	return `factory-manager-creation-submission-v1:${session.root}`;
}

export function readCreationSubmission(): CreationSubmission | null {
	const raw = sessionStorage.getItem(creationStorageKey());
	if (raw === null) return null;
	try {
		const value = JSON.parse(raw);
		if (
			value &&
			Object.keys(value).sort().join(",") === "invocation,name,review,root" &&
			value.root === session?.root &&
			typeof value.name === "string" &&
			/^[a-z0-9][a-z0-9-]*$/.test(value.name) &&
			[value.review, value.invocation].every(
				(id) => typeof id === "string" && /^[a-f0-9]{32}$/.test(id),
			)
		)
			return {
				name: value.name,
				body: { review: value.review, invocation: value.invocation },
			};
	} catch {
		// Preserve unreadable receipts for inspection.
	}
	throw new Error(
		"The saved creation submission is unreadable. Check Jobs before creating another sandbox.",
	);
}

function sameCreationSubmission(a: CreationSubmission, b: CreationSubmission) {
	return (
		a.name === b.name &&
		a.body.review === b.body.review &&
		a.body.invocation === b.body.invocation
	);
}

export function saveCreationSubmission(value: CreationSubmission) {
	const prior = readCreationSubmission();
	if (prior) {
		if (sameCreationSubmission(prior, value)) return;
		throw new Error(
			"Check the earlier creation submission before starting another sandbox.",
		);
	}
	sessionStorage.setItem(
		creationStorageKey(),
		JSON.stringify({
			root: session?.root,
			name: value.name,
			review: value.body.review,
			invocation: value.body.invocation,
		}),
	);
}

export function clearCreationSubmission(value: CreationSubmission) {
	const prior = readCreationSubmission();
	if (prior && sameCreationSubmission(prior, value))
		sessionStorage.removeItem(creationStorageKey());
}

type RootOperation = "library" | "defaults";
function libraryStorageKey(kind: RootOperation = "library"): string {
	if (!session)
		throw new Error(
			`Pair this browser before submitting ${kind === "defaults" ? "workstation defaults" : "Library"} changes.`,
		);
	return `factory-manager-${kind}-submission-v1:${session.root}`;
}

export function readLibrarySubmission(
	kind: RootOperation = "library",
): LibrarySubmission | null {
	const label = kind === "defaults" ? "workstation defaults" : "Library";
	const saved = sessionStorage.getItem(libraryStorageKey(kind));
	if (!saved) return null;
	let value: LibrarySubmission & { root: string };
	try {
		value = JSON.parse(saved);
	} catch {
		throw new Error(
			`The saved ${label} submission contains unreadable JSON. Its browser record and host drafts are kept. Check Jobs before correcting this browser's saved submission record.`,
		);
	}
	if (
		!value ||
		value.root !== session?.root ||
		typeof value.title !== "string" ||
		!value.body ||
		typeof value.body.review !== "string" ||
		typeof value.body.invocation !== "string" ||
		!/^[a-f0-9]{32}$/.test(value.body.review) ||
		!/^[a-f0-9]{32}$/.test(value.body.invocation) ||
		typeof value.body.confirmation !== "string"
	)
		throw new Error(
			`The saved ${label} submission could not be read. Its browser record and host drafts are kept. Check Jobs before correcting this browser's saved submission record.`,
		);
	return value;
}

export function saveLibrarySubmission(
	value: LibrarySubmission | null,
	kind: RootOperation = "library",
): void {
	if (value) {
		if (!session)
			throw new Error(
				`Pair this browser before submitting ${kind === "defaults" ? "workstation defaults" : "Library"} changes.`,
			);
		sessionStorage.setItem(
			libraryStorageKey(kind),
			JSON.stringify({ ...value, root: session.root }),
		);
	} else sessionStorage.removeItem(libraryStorageKey(kind));
}

export function clearLibrarySubmission(
	value: LibrarySubmission,
	kind: RootOperation = "library",
): void {
	if (readLibrarySubmission(kind)?.body.invocation === value.body.invocation)
		saveLibrarySubmission(null, kind);
}
export class APIError extends Error {
	constructor(
		message: string,
		public readonly status: number,
		public readonly admission?: string,
		public readonly busy = false,
	) {
		super(message);
	}
}
let session: Session | null = null;
try {
	session = JSON.parse(sessionStorage.getItem(key) || "null") as Session | null;
} catch {
	session = null;
}

export function sessionHeaders(): Record<string, string> {
	return session
		? {
				Authorization: `Bearer ${session.token}`,
				"X-Factory-Build": session.build,
			}
		: {};
}

export async function api<T>(
	path: string,
	body?: object,
	signal?: AbortSignal,
): Promise<T> {
	const response = await fetch(path, {
		method: body === undefined ? "GET" : "POST",
		headers: {
			...(body === undefined ? {} : { "Content-Type": "application/json" }),
			...(session
				? {
						Authorization: `Bearer ${session.token}`,
						"X-Factory-Build": session.build,
					}
				: {}),
		},
		...(body === undefined ? {} : { body: JSON.stringify(body) }),
		cache: "no-store",
		...(signal ? { signal } : {}),
	});
	const text = await response.text();
	let result: unknown;
	try {
		result = JSON.parse(text);
	} catch {
		throw new APIError(
			`Factory returned HTTP ${response.status} without a JSON control reply: ${text.slice(0, 4096) || "No response body."}${text.length > 4096 ? " [Response truncated]" : ""} Check the manager connection before retrying.`,
			response.status,
		);
	}
	const error =
		typeof result === "object" && result !== null
			? (result as { error?: unknown; admission?: unknown; busy?: unknown })
			: null;
	if (!response.ok)
		throw new APIError(
			(typeof error?.error === "string" ? error.error : "") ||
				`Factory returned HTTP ${response.status}. Reload the manager.`,
			response.status,
			typeof error?.admission === "string" ? error.admission : undefined,
			error?.busy === true,
		);
	return result as T;
}

export async function pair(): Promise<void> {
	const code = new URLSearchParams(location.hash.slice(1)).get("pair");
	if (code) {
		session = await api<Session>("/api/pair", { code });
		sessionStorage.setItem(key, JSON.stringify(session));
		history.replaceState(null, "", location.pathname + location.search);
	}
	if (!session)
		throw new Error(
			"Open a fresh Factory web link from your terminal to pair this browser. Your saved drafts stay on this computer.",
		);
}

export function clearCopiedManagerSession(storage: Storage): void {
	storage.removeItem(key);
}

export function newID(): string {
	return crypto.randomUUID().replaceAll("-", "");
}

export interface ServiceSubmission {
	name: string;
	instance: string;
	review: string;
	invocation: string;
}

type SandboxOperation =
	"service-setup" | "transfer" | "packages" | "chat-copy" | "service-data";
const sandboxOperations = {
	"service-setup": "service setup",
	transfer: "transfer",
	packages: "package installation",
	"chat-copy": "chat copy",
	"service-data": "service-data operation",
};

function sandboxSubmissionKey(
	name: string,
	instance: string,
	operation: SandboxOperation,
) {
	if (!session)
		throw new Error(
			`Pair this browser before applying ${sandboxOperations[operation]}.`,
		);
	return `factory-manager-${operation}-v1:${session.root}:${encodeURIComponent(name)}:${instance}`;
}

export function readSandboxSubmission(
	name: string,
	instance: string,
	operation: SandboxOperation = "service-setup",
): ServiceSubmission | null {
	const raw = sessionStorage.getItem(
		sandboxSubmissionKey(name, instance, operation),
	);
	if (raw === null) return null;
	try {
		const value = JSON.parse(raw);
		if (
			value.root === session?.root &&
			value.name === name &&
			value.instance === instance &&
			Object.keys(value).sort().join(",") ===
				"instance,invocation,name,review,root" &&
			[value.instance, value.review, value.invocation].every(
				(id) => typeof id === "string" && /^[0-9a-f]{32}$/.test(id),
			)
		)
			return {
				name,
				instance,
				review: value.review,
				invocation: value.invocation,
			};
	} catch {
		/* Keep an unreadable record until the user checks Jobs. */
	}
	throw new Error(
		`The saved ${sandboxOperations[operation]} submission is unreadable. Check Jobs before applying another change.`,
	);
}

export function saveSandboxSubmission(
	{ name, instance, review, invocation }: ServiceSubmission,
	operation: SandboxOperation = "service-setup",
) {
	const existing = readSandboxSubmission(name, instance, operation);
	if (
		existing &&
		(existing.review !== review || existing.invocation !== invocation)
	)
		throw new Error(
			`Check the earlier ${sandboxOperations[operation]} submission before applying another change.`,
		);
	sessionStorage.setItem(
		sandboxSubmissionKey(name, instance, operation),
		JSON.stringify({ root: session?.root, name, instance, review, invocation }),
	);
}

export function clearSandboxSubmission(
	value: ServiceSubmission,
	operation: SandboxOperation = "service-setup",
) {
	const previous = readSandboxSubmission(value.name, value.instance, operation);
	if (
		previous?.invocation === value.invocation &&
		previous.review === value.review
	) {
		sessionStorage.removeItem(
			sandboxSubmissionKey(value.name, value.instance, operation),
		);
	}
}

export interface CleanupSubmission extends ServiceSubmission {
	confirmation: string;
	acknowledgements?: string[];
}

function cleanupSubmissionKey(name: string, instance: string) {
	if (!session) throw new Error("Pair this browser before applying cleanup.");
	return `factory-manager-creation-cleanup-v1:${session.root}:${encodeURIComponent(name)}:${instance}`;
}

function cleanupSubmission(value: unknown): CleanupSubmission {
	const row = value as Record<string, unknown> | null;
	const hasAcknowledgements = !!row && Object.hasOwn(row, "acknowledgements");
	const expected = hasAcknowledgements
		? "acknowledgements,confirmation,instance,invocation,name,review,root"
		: "confirmation,instance,invocation,name,review,root";
	if (
		!row ||
		Object.keys(row).sort().join(",") !== expected ||
		row.root !== session?.root ||
		typeof row.name !== "string" ||
		!row.name ||
		row.confirmation !== row.name ||
		![row.instance, row.review, row.invocation].every(
			(value) => typeof value === "string" && /^[0-9a-f]{32}$/.test(value),
		) ||
		(hasAcknowledgements &&
			(!Array.isArray(row.acknowledgements) ||
				!row.acknowledgements.length ||
				row.acknowledgements.some(
					(kind) => !["containers", "volumes", "networks"].includes(kind),
				) ||
				new Set(row.acknowledgements).size !== row.acknowledgements.length))
	)
		throw new Error(
			"The saved cleanup submission is unreadable. Its original record is kept; check Jobs before another cleanup.",
		);
	return {
		name: row.name,
		confirmation: row.name,
		instance: row.instance as string,
		review: row.review as string,
		invocation: row.invocation as string,
		...(hasAcknowledgements
			? { acknowledgements: [...(row.acknowledgements as string[])].sort() }
			: {}),
	};
}

/** Keep the exact consent and invocation; only an explicit retry submits it. */
export function saveCleanupSubmission(value: CleanupSubmission) {
	const checked = cleanupSubmission({ root: session?.root, ...value });
	const key = cleanupSubmissionKey(checked.name, checked.instance);
	const raw = sessionStorage.getItem(key);
	if (
		raw !== null &&
		JSON.stringify(cleanupSubmission(JSON.parse(raw))) !==
			JSON.stringify(checked)
	)
		throw new Error(
			"Check the earlier cleanup submission before replacing its receipt.",
		);
	sessionStorage.setItem(
		key,
		JSON.stringify({ root: session?.root, ...checked }),
	);
	window.dispatchEvent(new Event("factory-creation-cleanup-receipts"));
}

export function clearCleanupSubmission(value: CleanupSubmission) {
	const key = cleanupSubmissionKey(value.name, value.instance);
	const raw = sessionStorage.getItem(key);
	if (raw !== null) {
		const previous = cleanupSubmission(JSON.parse(raw));
		if (
			previous.review === value.review &&
			previous.invocation === value.invocation
		) {
			sessionStorage.removeItem(key);
			window.dispatchEvent(new Event("factory-creation-cleanup-receipts"));
		}
	}
}

/** Enumerate only this paired root; unreadable siblings remain recoverable. */
export function readCleanupSubmissions(name?: string): {
	values: CleanupSubmission[];
	errors: string[];
} {
	const result: { values: CleanupSubmission[]; errors: string[] } = {
		values: [],
		errors: [],
	};
	if (!session) return result;
	const prefix = `factory-manager-creation-cleanup-v1:${session.root}:`;
	const keys = Array.from({ length: sessionStorage.length }, (_, index) =>
		sessionStorage.key(index),
	);
	for (const selected of keys) {
		if (
			!selected?.startsWith(prefix) ||
			(name && !selected.startsWith(`${prefix}${encodeURIComponent(name)}:`))
		)
			continue;
		try {
			const value = cleanupSubmission(
				JSON.parse(sessionStorage.getItem(selected) || "null"),
			);
			if (cleanupSubmissionKey(value.name, value.instance) !== selected)
				throw new Error();
			result.values.push(value);
		} catch {
			result.errors.push(
				"A saved cleanup receipt is unreadable. Check Jobs; its original record is kept.",
			);
		}
	}
	return result;
}

export {
	clearSandboxSubmission as clearServiceSubmission,
	readSandboxSubmission as readServiceSubmission,
	saveSandboxSubmission as saveServiceSubmission,
};
