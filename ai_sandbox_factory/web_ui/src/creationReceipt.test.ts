import { afterEach, expect, test, vi } from "vitest";
import {
	clearCreationSubmission,
	pair,
	readCreationSubmission,
	saveCreationSubmission,
} from "./api";

afterEach(() => vi.unstubAllGlobals());

test("creation admission keeps one exact public receipt per root through late replies and damaged storage", async () => {
	const records = new Map<string, string>();
	vi.stubGlobal("sessionStorage", {
		setItem: (k: string, value: string) => records.set(k, value),
		getItem: (k: string) => records.get(k) ?? null,
		removeItem: (k: string) => records.delete(k),
	});
	vi.stubGlobal("location", {
		hash: "#pair=fixture",
		pathname: "/",
		search: "",
	});
	vi.stubGlobal("history", { replaceState: vi.fn() });
	async function connect(root: string) {
		vi.stubGlobal(
			"fetch",
			vi
				.fn()
				.mockResolvedValue(
					new Response(
						JSON.stringify({ root, token: "fixture-token", build: "fixture" }),
					),
				),
		);
		await pair();
	}
	const first = {
		name: "new-one",
		body: { review: "a".repeat(32), invocation: "b".repeat(32) },
	};
	const later = {
		name: "another",
		body: { review: "c".repeat(32), invocation: "d".repeat(32) },
	};
	await connect("one");
	saveCreationSubmission(first);
	saveCreationSubmission(first);
	expect(() => saveCreationSubmission(later)).toThrow("earlier creation");
	expect(readCreationSubmission()).toEqual(first);
	await connect("two");
	expect(readCreationSubmission()).toBeNull();
	saveCreationSubmission(later);
	await connect("one");
	clearCreationSubmission(first);
	saveCreationSubmission(later);
	for (const stale of [
		first,
		{ ...later, body: { ...later.body, review: first.body.review } },
		{ ...later, body: { ...later.body, invocation: first.body.invocation } },
	]) {
		clearCreationSubmission(stale);
		expect(readCreationSubmission()).toEqual(later);
	}
	const key = "factory-manager-creation-submission-v1:one";
	expect(JSON.parse(records.get(key) || "{}")).toEqual({
		root: "one",
		name: later.name,
		...later.body,
	});
	for (const invalid of [
		"",
		"{",
		JSON.stringify({ root: "wrong", name: later.name, ...later.body }),
		JSON.stringify({
			root: "one",
			name: later.name,
			...later.body,
			token: "surplus",
		}),
	]) {
		records.set(key, invalid);
		expect(() => readCreationSubmission()).toThrow("unreadable");
		expect(() => clearCreationSubmission(later)).toThrow("unreadable");
		expect(() => saveCreationSubmission(first)).toThrow("unreadable");
		expect(records.get(key)).toBe(invalid);
	}
});
