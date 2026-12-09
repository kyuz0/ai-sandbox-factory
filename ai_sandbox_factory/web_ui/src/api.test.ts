import { afterEach, expect, test, vi } from "vitest";
import {
	APIError,
	api,
	pair,
	readLibrarySubmission,
	saveLibrarySubmission,
} from "./api";

afterEach(() => vi.unstubAllGlobals());

test("uncertain Library submissions survive root changes without sharing retry bodies", async () => {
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
	saveLibrarySubmission(first);
	await connect("second-root");
	expect(readLibrarySubmission()).toBeNull();
	saveLibrarySubmission(second);
	await connect("first-root");
	expect(readLibrarySubmission()).toMatchObject(first);
	saveLibrarySubmission(null);
	await connect("second-root");
	expect(readLibrarySubmission()).toMatchObject(second);
	const recordKey = "factory-manager-library-submission-v1:second-root";
	for (const malformed of [
		"{incomplete",
		JSON.stringify({ root: "second-root", body: null, title: "Invalid" }),
	]) {
		records.set(recordKey, malformed);
		expect(() => readLibrarySubmission()).toThrow();
		expect(records.get(recordKey)).toBe(malformed);
	}
});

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
