import { describe, expect, it } from "vitest";
import { DraftQueue, type DraftStatus } from "./draftQueue";
import type { Draft, Form } from "./types";

const forms = (memory: string): Form[] => [
	{ section: "resources", values: { memory } },
];
const saved = (id: string, revision: number, sections: Form[]): Draft => ({
	id,
	revision,
	sections,
	name: "example",
	instance: "instance",
	updated: 1,
});

describe("owned draft writer failure and interruption boundaries", () => {
	it("keeps a defaults baseline and key intent with each coalesced public snapshot", async () => {
		type Content = {
			receipt: string;
			sections: Form[];
			search_key_providers: string[];
		};
		let release: () => void = () => {};
		const gate = new Promise<void>((resolve) => {
			release = resolve;
		});
		const calls: { revision: number; content: Content }[] = [];
		const queue = new DraftQueue<Content>(
			{ id: "defaults", revision: 0 },
			async (identity, content) => {
				calls.push({ revision: identity.revision, content });
				if (calls.length === 1) await gate;
				return saved(identity.id, identity.revision + 1, content.sections);
			},
			() => {},
		);
		queue.queue({
			receipt: "baseline-a",
			sections: forms("8g"),
			search_key_providers: [],
		});
		const latest = {
			receipt: "baseline-a",
			sections: forms("12g"),
			search_key_providers: ["brave"],
		};
		queue.queue(latest);
		latest.receipt = "unrelated-baseline";
		latest.sections[0].values.memory = "24g";
		latest.search_key_providers.length = 0;
		release();
		await queue.flush();
		expect(calls).toEqual([
			{
				revision: 0,
				content: {
					receipt: "baseline-a",
					sections: forms("8g"),
					search_key_providers: [],
				},
			},
			{
				revision: 1,
				content: {
					receipt: "baseline-a",
					sections: forms("12g"),
					search_key_providers: ["brave"],
				},
			},
		]);
	});

	it("discards failed local edits only after the active writer finishes, without retrying them", async () => {
		let rejectSave: (error: Error) => void = () => {};
		const gate = new Promise<never>((_, reject) => {
			rejectSave = reject;
		});
		const calls: { id: string; sections: Form[] }[] = [];
		const queue = new DraftQueue(
			{ id: "old", revision: 0 },
			async (identity, sections) => {
				calls.push({ id: identity.id, sections });
				if (identity.id === "old") await gate;
				return saved(identity.id, identity.revision + 1, sections);
			},
			() => {},
		);
		queue.queue(forms("8g"));
		queue.queue(forms("10g"));
		expect(() => queue.discardLocal({ id: "new", revision: 0 })).toThrow(
			"current save",
		);
		expect(queue.identity.id).toBe("old");
		rejectSave(new Error("Save failed"));
		await expect(queue.flush()).rejects.toThrow("Save failed");
		queue.discardLocal({ id: "new", revision: 0 });
		expect(queue.pending).toBe(false);
		expect(queue.failure).toBe("");
		queue.retry();
		await queue.flush();
		expect(calls).toEqual([{ id: "old", sections: forms("8g") }]);
		queue.queue(forms("16g"));
		await queue.flush();
		expect(calls.at(-1)).toEqual({ id: "new", sections: forms("16g") });
		expect(queue.identity).toEqual({ id: "new", revision: 1 });
	});
	it("serializes writes and coalesces only unsent snapshots while preserving latest edits", async () => {
		let release: (() => void) | undefined;
		const gate = new Promise<void>((resolve) => {
			release = resolve;
		});
		const calls: { id: string; revision: number; sections: Form[] }[] = [];
		const statuses: DraftStatus[] = [];
		const queue = new DraftQueue(
			{ id: "draft", revision: 0 },
			async (identity, sections) => {
				calls.push({ ...identity, sections });
				if (calls.length === 1) await gate;
				return saved(identity.id, identity.revision + 1, sections);
			},
			(status) => statuses.push(status),
		);
		queue.queue(forms("5g"));
		queue.queue(forms("6g"));
		queue.queue(forms("8g"));
		expect(calls).toHaveLength(1);
		expect(queue.pending).toBe(true);
		release?.();
		await queue.flush();
		expect(calls.map((call) => [call.revision, call.sections])).toEqual([
			[0, forms("5g")],
			[1, forms("8g")],
		]);
		expect(statuses.at(-1)?.identity.revision).toBe(2);
		expect(statuses.at(-1)?.saving).toBe(false);
	});

	it("pauses failed saves without erasing later input; explicit retry sends the latest snapshot", async () => {
		let attempts = 0;
		const queue = new DraftQueue(
			{ id: "draft", revision: 3 },
			async (identity, sections) => {
				attempts += 1;
				if (attempts === 1) throw new Error("Synthetic disk failure");
				return saved(identity.id, identity.revision + 1, sections);
			},
			() => {},
		);
		queue.queue(forms("6g"));
		await expect(queue.flush()).rejects.toThrow("Synthetic disk failure");
		queue.queue(forms("9g"));
		expect(attempts).toBe(1);
		expect(queue.identity.revision).toBe(3);
		queue.retry();
		await queue.flush();
		expect(attempts).toBe(2);
		expect(queue.identity.revision).toBe(4);
	});

	it("retains conflicted work in an explicitly separate draft without overwriting another view", async () => {
		const calls: string[] = [];
		const queue = new DraftQueue(
			{ id: "conflicted", revision: 2 },
			async (identity, sections) => {
				calls.push(identity.id);
				if (identity.id === "conflicted")
					throw new Error("Draft changed in another view");
				return saved(identity.id, 1, sections);
			},
			() => {},
		);
		queue.queue(forms("12g"));
		await expect(queue.flush()).rejects.toThrow("another view");
		queue.fork("separate");
		await queue.flush();
		expect(calls).toEqual(["conflicted", "separate"]);
		expect(queue.identity).toEqual({ id: "separate", revision: 1 });
	});
});
