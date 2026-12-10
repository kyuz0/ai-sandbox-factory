import { describe, expect, it } from "vitest";
import {
	changedCategories,
	changedForms,
	equal,
	groupSummary,
	selectedMembers,
	withSearchKeyForms,
} from "./forms";
import type { Control, Field } from "./types";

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

it("collapsed groups describe toggles, rows and instructions without revealing private text", () => {
	const fields: Field[] = [
		{ key: "browser", label: "Browser tools", type: "checkbox", value: false },
		{ key: "folders", label: "Additional folders", type: "rows", value: [] },
		{ key: "prompt", label: "Instructions", type: "textarea", value: "" },
		{
			key: "key",
			label: "Credential",
			type: "text",
			value: "private-value",
			private: true,
		},
		{
			key: "hidden",
			label: "Hidden",
			type: "text",
			value: "hidden-value",
			visible_when: { editor: "browser" },
		},
	];
	expect(
		groupSummary(fields, {
			browser: true,
			folders: [{ name: "data", source: "/data", read_only: true }],
			prompt: "Long user instructions",
		}),
	).toBe("Browser tools: On · Additional folders: 1 · Instructions: set");
	expect(groupSummary(fields.slice(0, 1), {})).toBe("Browser tools: Off");
});

it("collapsed summaries hide inactive dependent choices without losing their values", () => {
	const fields: Field[] = [
		{ key: "enabled", label: "Voice input", type: "checkbox", value: false },
		{
			key: "source",
			label: "Service",
			type: "select",
			value: "local",
			depends: "enabled",
			choices: [["Local speech server", "local"]],
		},
		{
			key: "custom",
			label: "Custom service",
			type: "checkbox",
			value: true,
			depends: "enabled",
		},
		{
			key: "endpoint",
			label: "Endpoint",
			type: "text",
			value: "https://speech.example.test",
			depends: "custom",
		},
	];
	expect(groupSummary(fields, {})).toBe("Voice input: Off");
	expect(groupSummary(fields, { enabled: true })).toBe(
		"Voice input: On · Local speech server · Custom service: On · Endpoint: set",
	);
	expect(fields[3].value).toBe("https://speech.example.test");
});

describe("combined draft contract", () => {
	it("records key-only provider intent without putting credentials in the draft", () => {
		const provider: Control = {
			id: "search-provider:brave",
			label: "Brave",
			category: "network-settings",
			settings_revision: "shown-search",
			fields: [
				{ key: "included", label: "Include", type: "checkbox", value: true },
				{
					key: "api_key",
					label: "API key",
					type: "password",
					secret: true,
					value: "",
				},
			],
		};
		const original = changedForms([provider], {
			[provider.id]: { api_key: "synthetic-private" },
		});
		expect(original).toEqual([]);
		expect(withSearchKeyForms([provider], original, ["brave"])).toEqual([
			{
				section: provider.id,
				values: { included: true, settings_revision: "shown-search" },
			},
		]);
		expect(original).toEqual([]);
		const removal = [
			{
				section: provider.id,
				values: { included: false, settings_revision: "old" },
			},
		];
		expect(withSearchKeyForms([provider], removal, ["brave"])).toEqual(removal);
		expect(withSearchKeyForms([provider], [], ["unknown"])).toEqual([]);
	});
	it("Add provider stages its explicit membership even when the shared form defaults to included", () => {
		const provider: Control = {
			id: "search-provider:searxng",
			label: "SearXNG",
			category: "network-settings",
			action: "add-search-provider",
			settings_revision: "current",
			fields: [
				{
					key: "included",
					label: "Include this provider",
					type: "checkbox",
					value: true,
				},
				{ key: "endpoint", label: "Server URL", type: "text", value: "" },
			],
		};
		expect(changedForms([provider], {})).toEqual([]);
		expect(
			changedForms([provider], {
				[provider.id]: {
					included: true,
					endpoint: "https://search.example.test",
				},
			}),
		).toEqual([
			{
				section: provider.id,
				values: {
					included: true,
					endpoint: "https://search.example.test",
					settings_revision: "current",
				},
			},
		]);
	});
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
