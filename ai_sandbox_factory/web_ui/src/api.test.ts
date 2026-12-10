import { afterEach, expect, test, vi } from "vitest";
import {
	APIError,
	api,
	clearCopiedManagerSession,
	clearLibrarySubmission,
	clearOpenSubmission,
	clearSandboxSubmission,
	clearServiceSubmission,
	pair,
	readLibrarySubmission,
	readOpenSubmission,
	readSandboxSubmission,
	readServiceSubmission,
	saveLibrarySubmission,
	saveOpenSubmission,
	saveSandboxSubmission,
	saveServiceSubmission,
} from "./api";

afterEach(() => vi.unstubAllGlobals());

test("Open retries stay bound to their root and sandbox and retain uncertain records", async () => {
	const records = new Map<string, string>();
	const storage: Storage = {
		get length() {
			return records.size;
		},
		clear: () => records.clear(),
		key: (index: number) => [...records.keys()][index] ?? null,
		getItem: (key: string) => records.get(key) ?? null,
		setItem: (key: string, value: string) => records.set(key, value),
		removeItem: (key: string) => records.delete(key),
	};
	vi.stubGlobal("sessionStorage", storage);
	vi.stubGlobal("history", { replaceState: vi.fn() });
	vi.stubGlobal("location", {
		hash: "#pair=synthetic",
		pathname: "/",
		search: "",
	});
	const connect = async (root: string) => {
		vi.stubGlobal(
			"fetch",
			vi
				.fn()
				.mockResolvedValue(
					new Response(
						JSON.stringify({ root, token: "synthetic", build: "fixture" }),
					),
				),
		);
		await pair();
	};
	const receipt = {
		name: "first",
		body: {
			review: "a".repeat(32),
			instance: "b".repeat(32),
			invocation: "c".repeat(32),
			confirmation: "" as const,
		},
	};
	await connect("root-a");
	saveOpenSubmission(receipt);
	expect(readOpenSubmission("other")).toBeNull();
	await connect("root-b");
	expect(readOpenSubmission("first")).toBeNull();
	await connect("root-a");
	expect(readOpenSubmission("first")).toEqual(receipt);
	const target = {
		action: "open-browser" as const,
		instance: receipt.body.instance,
	};
	const alternative = {
		...receipt,
		target,
		body: { ...receipt.body, invocation: "e".repeat(32) },
	};
	saveOpenSubmission(alternative);
	expect(readOpenSubmission("first", target)).toEqual(alternative);
	expect(
		readOpenSubmission("first", { ...target, instance: "1".repeat(32) }),
	).toBeNull();
	expect(readOpenSubmission("first")).toEqual(receipt);
	const alternativeKey = `factory-manager-open-v1:root-a:first:open-browser:${target.instance}`;
	records.set(
		alternativeKey,
		JSON.stringify({
			...alternative,
			body: { ...alternative.body, instance: "2".repeat(32) },
		}),
	);
	expect(() => readOpenSubmission("first", target)).toThrow();
	expect(() => clearOpenSubmission(alternative)).toThrow();
	saveOpenSubmission(alternative);
	clearOpenSubmission(alternative);
	expect(readOpenSubmission("first")).toEqual(receipt);
	const newer = {
		...receipt,
		body: { ...receipt.body, invocation: "d".repeat(32) },
	};
	saveOpenSubmission(newer);
	clearOpenSubmission(receipt);
	expect(readOpenSubmission("first")).toEqual(newer);
	const key = "factory-manager-open-v1:root-a:first";
	for (const malformed of [
		"{incomplete",
		JSON.stringify({ ...receipt, name: "wrong" }),
		JSON.stringify({ ...receipt, target: {} }),
		JSON.stringify({ ...receipt, body: null }),
	]) {
		records.set(key, malformed);
		expect(() => readOpenSubmission("first")).toThrow();
		expect(() => clearOpenSubmission(receipt)).toThrow();
		expect(records.get(key)).toBe(malformed);
	}
	saveOpenSubmission(newer);
	clearCopiedManagerSession(storage);
	expect(records.has("factory-manager-session-v1")).toBe(false);
	expect(readOpenSubmission("first")).toEqual(newer);
	clearOpenSubmission(newer);
	expect(readOpenSubmission("first")).toBeNull();
	vi.stubGlobal("sessionStorage", {
		...storage,
		setItem: () => {
			throw new Error("Synthetic storage failure");
		},
	});
	expect(() => saveOpenSubmission(receipt)).toThrow(
		"Synthetic storage failure",
	);
});

test.each(["library", "defaults"] as const)(
	"uncertain %s submissions survive root changes without sharing retry bodies",
	async (kind) => {
		const records = new Map<string, string>();
		vi.stubGlobal("sessionStorage", {
			getItem: (key: string) => records.get(key) ?? null,
			setItem: (key: string, value: string) => records.set(key, value),
			removeItem: (key: string) => records.delete(key),
		});
		vi.stubGlobal("history", { replaceState: vi.fn() });
		vi.stubGlobal("location", {
			hash: "#pair=synthetic",
			pathname: "/",
			search: "",
		});
		const connect = async (root: string) => {
			vi.stubGlobal(
				"fetch",
				vi
					.fn()
					.mockResolvedValue(
						new Response(
							JSON.stringify({ root, token: "synthetic", build: "fixture" }),
						),
					),
			);
			await pair();
		};
		const first = {
			body: {
				review: "a".repeat(32),
				invocation: "b".repeat(32),
				confirmation: "First entry",
			},
			title: "Remove first entry",
		};
		const second = {
			body: {
				review: "c".repeat(32),
				invocation: "d".repeat(32),
				confirmation: "",
			},
			title: "Find second source",
		};
		await connect("first-root");
		saveLibrarySubmission(first, kind);
		const otherKind = kind === "library" ? "defaults" : "library";
		expect(readLibrarySubmission(otherKind)).toBeNull();
		saveLibrarySubmission(second, kind);
		clearLibrarySubmission(first, kind);
		expect(readLibrarySubmission(kind)).toMatchObject(second);
		saveLibrarySubmission(first, kind);
		await connect("second-root");
		expect(readLibrarySubmission(kind)).toBeNull();
		saveLibrarySubmission(second, kind);
		await connect("first-root");
		expect(readLibrarySubmission(kind)).toMatchObject(first);
		clearLibrarySubmission(first, kind);
		expect(readLibrarySubmission(kind)).toBeNull();
		await connect("second-root");
		expect(readLibrarySubmission(kind)).toMatchObject(second);
		const recordKey = `factory-manager-${kind}-submission-v1:second-root`;
		for (const malformed of [
			"{incomplete",
			JSON.stringify({ root: "second-root", body: null, title: "Invalid" }),
		]) {
			records.set(recordKey, malformed);
			expect(() => readLibrarySubmission(kind)).toThrow(
				kind === "defaults" ? "workstation defaults" : "Library",
			);
			expect(() => clearLibrarySubmission(second, kind)).toThrow();
			expect(records.get(recordKey)).toBe(malformed);
		}
	},
);

test("only an explicit pre-admission refusal allows editing the review", async () => {
	vi.stubGlobal(
		"fetch",
		vi.fn().mockResolvedValue(
			new Response(
				JSON.stringify({
					error: "Assigned key changed",
					admission: "not-admitted",
				}),
				{ status: 409 },
			),
		),
	);
	const result = api("/api/fixture/apply", {});
	await expect(result).rejects.toBeInstanceOf(APIError);
	await expect(result).rejects.toMatchObject({
		message: "Assigned key changed",
		admission: "not-admitted",
	});
});

test("an HTTP error alone cannot prove that an invocation was never admitted", async () => {
	vi.stubGlobal(
		"fetch",
		vi.fn().mockResolvedValue(
			new Response(JSON.stringify({ error: "Receipt could not be read" }), {
				status: 409,
			}),
		),
	);
	const result = api("/api/fixture/apply", {});
	await expect(result).rejects.toBeInstanceOf(APIError);
	await expect(result).rejects.toMatchObject({
		message: "Receipt could not be read",
		admission: undefined,
		busy: false,
	});
});

test("only explicit ownership contention permits a metadata retry", async () => {
	vi.stubGlobal(
		"fetch",
		vi
			.fn()
			.mockResolvedValue(
				new Response(
					JSON.stringify({ error: "Sandbox lifecycle is owned", busy: true }),
					{ status: 409 },
				),
			),
	);
	await expect(api("/api/fixture/provider-keys")).rejects.toMatchObject({
		status: 409,
		busy: true,
		admission: undefined,
	});
});

test("lost transport keeps its diagnostic and has no pre-admission guarantee", async () => {
	vi.stubGlobal(
		"fetch",
		vi
			.fn()
			.mockRejectedValue(new TypeError("Connection reset after submission")),
	);
	const result = api("/api/fixture/apply", {});
	await expect(result).rejects.toBeInstanceOf(TypeError);
	await expect(result).rejects.not.toBeInstanceOf(APIError);
	await expect(result).rejects.toThrow("Connection reset after submission");
});

test("a non-JSON server failure retains HTTP status, cause and uncertainty", async () => {
	vi.stubGlobal(
		"fetch",
		vi
			.fn()
			.mockResolvedValue(
				new Response("Upstream control transport reset", { status: 503 }),
			),
	);
	const result = api("/api/fixture/apply", {});
	await expect(result).rejects.toBeInstanceOf(APIError);
	await expect(result).rejects.toMatchObject({
		status: 503,
		admission: undefined,
	});
	await expect(result).rejects.toThrow(
		"HTTP 503 without a JSON control reply: Upstream control transport reset",
	);
});

test("service retries persist only exact public identifiers and keep malformed or newer receipts", async () => {
	const records = new Map<string, string>();
	vi.stubGlobal("sessionStorage", {
		getItem: (k: string) => records.get(k) ?? null,
		setItem: (k: string, v: string) => records.set(k, v),
		removeItem: (k: string) => records.delete(k),
	});
	vi.stubGlobal("location", {
		hash: "#pair=synthetic",
		pathname: "/",
		search: "",
	});
	vi.stubGlobal("history", { replaceState: vi.fn() });
	const connect = async (root: string) => {
		vi.stubGlobal(
			"fetch",
			vi
				.fn()
				.mockResolvedValue(
					new Response(
						JSON.stringify({ root, token: "synthetic", build: "fixture" }),
					),
				),
		);
		await pair();
	};
	const receipt = {
		name: "example",
		instance: "a".repeat(32),
		review: "b".repeat(32),
		invocation: "c".repeat(32),
	};
	const supplied = { ...receipt, credentials: { token: "synthetic-private" } };
	await connect("first-root");
	saveServiceSubmission(supplied);
	expect(readServiceSubmission(receipt.name, receipt.instance)).toEqual(
		receipt,
	);
	expect([...records.values()].join(" ")).not.toContain("synthetic-private");
	expect(readServiceSubmission(receipt.name, "e".repeat(32))).toBeNull();
	expect(readServiceSubmission("another", receipt.instance)).toBeNull();
	const transfer = {
		...receipt,
		review: "f".repeat(32),
		invocation: "1".repeat(32),
	};
	expect(
		readSandboxSubmission(receipt.name, receipt.instance, "transfer"),
	).toBeNull();
	saveSandboxSubmission(transfer, "transfer");
	expect(() => saveSandboxSubmission(receipt, "transfer")).toThrow();
	clearSandboxSubmission(receipt, "transfer");
	expect(
		readSandboxSubmission(receipt.name, receipt.instance, "transfer"),
	).toEqual(transfer);
	await connect("second-root");
	expect(
		readSandboxSubmission(receipt.name, receipt.instance, "transfer"),
	).toBeNull();
	expect(readServiceSubmission(receipt.name, receipt.instance)).toBeNull();
	await connect("first-root");
	const newer = { ...receipt, invocation: "e".repeat(32) };
	expect(() => saveServiceSubmission(newer)).toThrow();
	clearServiceSubmission(receipt);
	saveServiceSubmission(newer);
	clearServiceSubmission(receipt);
	expect(readServiceSubmission(receipt.name, receipt.instance)).toEqual(newer);
	const key = [...records.keys()].find((k) =>
		k.startsWith("factory-manager-service-setup-v1:"),
	);
	expect(key).toBeDefined();
	if (!key) throw new Error("Missing test receipt");
	records.set(key, "broken");
	expect(() => saveServiceSubmission(receipt)).toThrow();
	expect(() => clearServiceSubmission(newer)).toThrow();
	expect(records.get(key)).toBe("broken");
});
