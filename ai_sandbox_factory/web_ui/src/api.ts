interface Session {
	token: string;
	root: string;
	build: string;
}
const key = "factory-manager-session-v1";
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

export function newID(): string {
	return crypto.randomUUID().replaceAll("-", "");
}
