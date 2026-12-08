import { describe, expect, it } from "vitest";
import {
	changedCategories,
	changedForms,
	equal,
	selectedMembers,
} from "./forms";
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
	it("compares recovered connector rows by fields while preserving row order", () => {
		const first = { alias: "build", port: 22 };
		const recovered = { port: 22, alias: "build" };
		expect(equal([first], [recovered])).toBe(true);
		expect(equal([first], [{ ...recovered, port: 23 }])).toBe(false);
		expect(
			equal(
				[first, { alias: "other", port: 22 }],
				[{ alias: "other", port: 22 }, recovered],
			),
		).toBe(false);
	});

	it("keeps private inputs out of acknowledged drafts while retaining their public action", () => {
		const editor: Control = {
			id: "editor",
			label: "Editor",
			category: "editor-settings",
			settings_revision: "shown-editor",
			fields: [
				{
					key: "password_action",
					label: "Password",
					type: "select",
					value: "keep",
				},
				{
					key: "password",
					label: "New password",
					type: "password",
					secret: true,
					value: "",
				},
				{
					key: "private_text",
					label: "Private text",
					type: "text",
					private: true,
					value: "",
				},
			],
		};
		expect(
			changedForms([editor], {
				editor: {
					password_action: "set",
					password: "synthetic-secret",
					private_text: "private-value",
				},
			}),
		).toEqual([
			{
				section: "editor",
				values: { password_action: "set", settings_revision: "shown-editor" },
			},
		]);
	});
	it("retains folder changes and removals while ignoring object key order", () => {
		const original = {
			source: "/synthetic/reference",
			name: "reference",
			read_only: true,
		};
		expect(
			equal(
				[original],
				[
					{
						read_only: true,
						name: "reference",
						source: "/synthetic/reference",
					},
				],
			),
		).toBe(true);
		expect(equal([original], [{ ...original, read_only: false }])).toBe(false);
		const folderControls: Control[] = [
			{
				id: "directory",
				label: "Folders",
				category: "folders",
				fields: [
					{
						key: "extra_folders",
						label: "Additional host folders",
						type: "rows",
						row_kind: "folders",
						value: [original],
					},
				],
			},
		];
		expect(
			changedForms(folderControls, { directory: { extra_folders: [] } }),
		).toEqual([{ section: "directory", values: { extra_folders: [] } }]);
		expect(
			changedForms(folderControls, {
				directory: { extra_folders: [{ ...original, read_only: false }] },
			})[0].values.extra_folders,
		).toEqual([{ ...original, read_only: false }]);
	});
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
