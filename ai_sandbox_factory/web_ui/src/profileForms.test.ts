import { describe, expect, it } from "vitest";
import { changedForms } from "./forms";
import type { Control } from "./types";

describe("editable profile intent", () => {
	const fork: Control = {
		id: "profile",
		category: "resources",
		label: "Container profile",
		action: "profile-fork",
		fields: [
			{
				key: "destination",
				type: "text",
				label: "Folder",
				value: "/local/project-profile",
			},
		],
	};
	const attached = { ...fork, action: "profile-apply", fields: [] };
	it("includes the suggested or edited folder only when the user selected a fork", () => {
		expect(changedForms([fork], {})).toEqual([]);
		expect(
			changedForms([fork], { profile: { operation: "profile-fork" } }),
		).toEqual([
			{
				section: "profile",
				values: {
					operation: "profile-fork",
					destination: "/local/project-profile",
				},
			},
		]);
		const values = { operation: "profile-fork", destination: "/local/other" };
		expect(changedForms([fork], { profile: values })[0].values).toEqual(values);
		expect(
			changedForms([fork], { profile: { ...values, operation: "" } }),
		).toEqual([]);
	});
	it("recovers an explicit apply and preserves an older fork for validation after attachment", () => {
		const apply = { operation: "profile-apply" };
		expect(changedForms([attached], { profile: apply })[0].values).toEqual(
			apply,
		);
		const older = { operation: "profile-fork", destination: "/local/previous" };
		expect(changedForms([attached], { profile: older })[0].values).toEqual(
			older,
		);
	});
});
