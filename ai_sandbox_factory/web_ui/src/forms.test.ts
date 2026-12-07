import { describe, expect, it } from "vitest";
import { changedCategories, changedForms, selectedMembers } from "./forms";
import type { Control } from "./types";

const controls: Control[] = [
	{
		id: "destinations",
		label: "Destinations",
		category: "network-settings",
		fields: [
			{
				key: "website_groups",
				label: "Categories",
				type: "multi",
				value: ["one", "two"],
			},
		],
	},
	{
		id: "resources",
		label: "Resources",
		category: "resources",
		fields: [{ key: "memory", label: "Memory", type: "text", value: "4g" }],
	},
	{
		id: "web-search",
		label: "Web Search",
		category: "network-settings",
		settings_revision: "displayed-revision",
		fields: [
			{ key: "enabled", label: "Enabled", type: "checkbox", value: false },
		],
	},
];

describe("combined draft contract", () => {
	it("preserves changes and removals across areas without unchanged snapshots", () => {
		const forms = changedForms(controls, {
			destinations: { website_groups: ["one"] },
			resources: { memory: "8g" },
			"web-search": { enabled: false },
		});
		expect(forms).toEqual([
			{ section: "destinations", values: { website_groups: ["one"] } },
			{ section: "resources", values: { memory: "8g" } },
		]);
		expect([...changedCategories(controls, forms)]).toEqual([
			"network-settings",
			"resources",
		]);
	});
	it("keeps the displayed owner revision including after recovery", () => {
		expect(
			changedForms(controls, { "web-search": { enabled: true } })[0].values
				.settings_revision,
		).toBe("displayed-revision");
		expect(
			changedForms(controls, {
				"web-search": {
					enabled: true,
					settings_revision: "recovered-old-revision",
				},
			})[0].values.settings_revision,
		).toBe("recovered-old-revision");
	});
	it("group selection preserves members in other groups and clearing removes only its group", () => {
		expect(
			selectedMembers(["outside", "one"], ["one", "two", "three"], true),
		).toEqual(["outside", "one", "two", "three"]);
		expect(
			selectedMembers(
				["outside", "one", "three"],
				["one", "two", "three"],
				false,
			),
		).toEqual(["outside"]);
	});
});
