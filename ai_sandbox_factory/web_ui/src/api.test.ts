import { afterEach, expect, test, vi } from "vitest";
import { APIError, api } from "./api";

afterEach(() => vi.unstubAllGlobals());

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
