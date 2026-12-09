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
	body: {
		review: string;
		instance: string;
		invocation: string;
		confirmation: "";
	};
}
function openStorageKey(name: string): string {
	if (!session) throw new Error("Pair this browser before opening a sandbox.");
	return `factory-manager-open-v1:${session.root}:${encodeURIComponent(name)}`;
}
export function readOpenSubmission(name: string): OpenSubmission | null {
	const raw = sessionStorage.getItem(openStorageKey(name));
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
	sessionStorage.setItem(openStorageKey(value.name), JSON.stringify(value));
}
export function clearOpenSubmission(value: OpenSubmission): void {
	if (readOpenSubmission(value.name)?.body.invocation === value.body.invocation)
		sessionStorage.removeItem(openStorageKey(value.name));
}
const libraryKey = "factory-manager-library-submission-v1";
function libraryStorageKey(): string {
	if (!session)
		throw new Error("Pair this browser before submitting Library changes.");
	return `${libraryKey}:${session.root}`;
}

export function readLibrarySubmission(): LibrarySubmission | null {
	const saved = sessionStorage.getItem(libraryStorageKey());
	if (!saved) return null;
	let value: LibrarySubmission & { root: string };
	try {
		value = JSON.parse(saved);
	} catch {
		throw new Error(
			"The saved Library submission contains unreadable JSON. Its browser record and host drafts are kept. Check Jobs before correcting this browser's saved submission record.",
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
			"The saved Library submission could not be read. Its browser record and host drafts are kept. Check Jobs before correcting this browser's saved submission record.",
		);
	return value;
}

export function saveLibrarySubmission(value: LibrarySubmission | null): void {
	if (value) {
		if (!session)
			throw new Error("Pair this browser before submitting Library changes.");
		sessionStorage.setItem(
			libraryStorageKey(),
			JSON.stringify({ ...value, root: session.root }),
		);
	} else sessionStorage.removeItem(libraryStorageKey());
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

export async function signOut(): Promise<void> {
	await api("/api/logout", {});
	session = null;
	sessionStorage.removeItem(key);
}

export function clearCopiedManagerSession(storage: Storage): void {
	storage.removeItem(key);
}

export function newID(): string {
	return crypto.randomUUID().replaceAll("-", "");
}
