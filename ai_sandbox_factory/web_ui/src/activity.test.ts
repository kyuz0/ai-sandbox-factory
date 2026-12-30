import { describe, expect, it } from "vitest";
import {
	activityPage,
	compareActivityByTime,
	formatBytes,
	groupActivityByDestination,
	mergeActivityEvents,
	parseSseBlock,
} from "./ActivityView";
import type { ActivityEvent } from "./types";

const makeEvent = (
	id: number,
	destination = "api.github.com:443",
	time = "2026-12-29T16:10:00Z",
): ActivityEvent => ({
	id,
	time,
	sandbox: "dev",
	agent: "pi",
	container: "pi-sandbox-factory-dev-proxy",
	source: "gateway",
	outcome: "allowed",
	method: "CONNECT",
	destination,
	status: 200,
	duration_ms: 12,
	bytes: 2048,
	request_id: "",
	detail: "TCP_TUNNEL",
	network_mode: "allowlist",
});

describe("ActivityView helpers", () => {
	it("parses SSE blocks and ignores comments", () => {
		expect(parseSseBlock(": heartbeat")).toBeNull();
		expect(parseSseBlock('event: activity\ndata: {"id":1}\n')).toEqual({
			event: "activity",
			data: '{"id":1}',
		});
	});

	it("deduplicates and caps merged activity events by timestamp", () => {
		const merged = mergeActivityEvents(
			[
				makeEvent(1, "a.example:443", "2026-12-29T16:10:03Z"),
				makeEvent(2, "b.example:443", "2026-12-29T16:10:01Z"),
			],
			[
				makeEvent(2, "b.example:443", "2026-12-29T16:10:01Z"),
				makeEvent(3, "c.example:443", "2026-12-29T16:10:04Z"),
				makeEvent(4, "d.example:443", "2026-12-29T16:10:02Z"),
			],
			3,
		);
		expect(merged.map((row) => row.id)).toEqual([4, 1, 3]);
		expect(compareActivityByTime(merged[0], merged[2])).toBeLessThan(0);
	});

	it("formats byte counts cleanly", () => {
		expect(formatBytes(null)).toBe("—");
		expect(formatBytes(512)).toBe("512 B");
		expect(formatBytes(2048)).toBe("2.0 KiB");
		expect(formatBytes(2 * 1024 * 1024)).toBe("2.0 MiB");
	});

	it.each([0, 1, 24, 25, 26, 49, 50, 51, 999, 1000])(
		"pages %i events without gaps or overlaps",
		(total) => {
			const rows = Array.from({ length: total }, (_, i) => makeEvent(i));
			const events = groupActivityByDestination(rows)[0]?.events ?? [];
			const visible = [];
			const { pages } = activityPage(events.length, 0);
			for (let i = 0; i < pages; i++) {
				const { start, end } = activityPage(events.length, i);
				expect(end - start).toBeLessThanOrEqual(25);
				visible.push(...events.slice(start, end));
			}
			expect(visible.map((row) => row.id)).toEqual(
				rows.map((row) => row.id).reverse(),
			);
			expect(activityPage(total, pages + 2).current).toBe(pages - 1);
		},
	);

	it("keeps equal-time, late and repeated events in chronological order", () => {
		const a = makeEvent(1, "one");
		const b = makeEvent(2, "two");
		const c = makeEvent(3, "one");
		const snapshot = mergeActivityEvents([], [c, a, c]);
		const rows = mergeActivityEvents(snapshot, [b]);
		expect(mergeActivityEvents(rows, [b])).toBe(rows);
		expect(rows.map((row) => row.id)).toEqual([1, 2, 3]);
		expect(
			groupActivityByDestination(rows).map((group) => group.latest.id),
		).toEqual([3, 2]);
		expect(
			groupActivityByDestination(rows, "asc").map((group) => group.latest.id),
		).toEqual([2, 3]);
		const next = mergeActivityEvents(rows, [makeEvent(4)], 3);
		expect(next.map((row) => row.id)).toEqual([2, 3, 4]);
		expect(rows.map((row) => row.id)).toEqual([1, 2, 3]);
	});

	it("groups events by destination and sorts by most recent child timestamp", () => {
		const googleOld = makeEvent(1, "google.com:443", "2026-12-29T16:10:01Z");
		const githubMid = makeEvent(
			2,
			"api.github.com:443",
			"2026-12-29T16:10:05Z",
		);
		const googleNew = {
			...makeEvent(3, "google.com:443", "2026-12-29T16:10:09Z"),
			outcome: "denied" as const,
			bytes: 512,
		};
		const desc = groupActivityByDestination(
			[googleOld, githubMid, googleNew],
			"desc",
		);
		expect(desc.map((group) => group.key)).toEqual([
			"google.com:443",
			"api.github.com:443",
		]);
		expect(desc[0].events.map((event) => event.id)).toEqual([3, 1]);
		expect(desc[0].totalBytes).toBe(2560);
		expect(desc[0].outcome).toBe("denied");
		expect(desc[0].counts).toEqual({
			allowed: 1,
			denied: 1,
			error: 0,
			info: 0,
		});

		const asc = groupActivityByDestination(
			[googleOld, githubMid, googleNew],
			"asc",
		);
		expect(asc.map((group) => group.key)).toEqual([
			"api.github.com:443",
			"google.com:443",
		]);
		expect(asc[1].events.map((event) => event.id)).toEqual([1, 3]);
	});
});
