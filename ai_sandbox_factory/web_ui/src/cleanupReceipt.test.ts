import { afterEach, expect, test, vi } from "vitest";
import {
	clearCleanupSubmission,
	pair,
	readCleanupSubmissions,
	saveCleanupSubmission,
} from "./api";

afterEach(() => vi.unstubAllGlobals());
test("Cleanup keeps exact consent, root and uncertain records without replacement", async () => {
	const records = new Map<string, string>();
	vi.stubGlobal("sessionStorage", {
		get length() {
			return records.size;
		},
		key: (index: number) => [...records.keys()][index] ?? null,
		getItem: (key: string) => records.get(key) ?? null,
		setItem: (key: string, value: string) => records.set(key, value),
		removeItem: (key: string) => records.delete(key),
	});
	vi.stubGlobal("window", { dispatchEvent: vi.fn() });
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
	await connect("root-a");
	const receipt = {
		name: "reviewed-target",
		instance: "a".repeat(32),
		review: "b".repeat(32),
		invocation: "c".repeat(32),
		confirmation: "reviewed-target",
		acknowledgements: ["volumes", "containers"],
	};
	saveCleanupSubmission(receipt);
	expect(readCleanupSubmissions().values).toEqual([
		{ ...receipt, acknowledgements: ["containers", "volumes"] },
	]);
	saveCleanupSubmission({
		...receipt,
		acknowledgements: ["containers", "volumes"],
	});
	expect(() =>
		saveCleanupSubmission({ ...receipt, invocation: "d".repeat(32) }),
	).toThrow("earlier cleanup");
	clearCleanupSubmission({ ...receipt, invocation: "d".repeat(32) });
	expect(readCleanupSubmissions().values).toHaveLength(1);
	await connect("root-b");
	expect(readCleanupSubmissions().values).toHaveLength(0);
	await connect("root-a");
	expect(readCleanupSubmissions("different").values).toHaveLength(0);
	const key = [...records.keys()].find((value) =>
		value.startsWith("factory-manager-creation-cleanup-v1:"),
	);
	expect(key).toBeTruthy();
	records.set(key as string, "broken JSON");
	expect(readCleanupSubmissions().errors).toHaveLength(1);
	expect(() => saveCleanupSubmission(receipt)).toThrow();
	expect(records.get(key as string)).toBe("broken JSON");
	records.set(key as string, JSON.stringify({ root: "root-a", ...receipt }));
	clearCleanupSubmission(receipt);
	expect(readCleanupSubmissions().values).toHaveLength(0);
	// State-only deletion has no invented resource acknowledgements.
	const partial = { ...receipt, acknowledgements: undefined };
	delete partial.acknowledgements;
	saveCleanupSubmission(partial);
	expect(readCleanupSubmissions().values).toEqual([partial]);
});
