import { expect, it } from "vitest";
import catalog from "../../browser_assets/settings-categories.json";
import { creationCategories, orderCreationGroups } from "./settingsCategories";

it("uses the shared terminal category order for every supported coding agent", () => {
	for (const agent of ["pi", "codex", "claude", "agy"]) {
		const ids = agent === "pi" ? catalog.pi : catalog.native;
		const source = ids
			.slice()
			.reverse()
			.map((id) => ({ id, label: "old label", draft: { text: id } }));
		const ordered = orderCreationGroups(
			[
				{ id: "identity", label: "Sandbox", draft: { text: "keep" } },
				...source,
			],
			agent,
		);
		expect(ordered.map((group) => group.id)).toEqual(["identity", ...ids]);
		expect(ordered.slice(1).map((group) => group.label)).toEqual(
			creationCategories(agent).map((group) => group.label),
		);
		for (const group of source) {
			expect(ordered.find((item) => item.id === group.id)?.draft).toBe(
				group.draft,
			);
			expect(group.label).toBe("old label");
		}
	}
});

it("orders a partial form without flattening or losing retained fields", () => {
	const groups = [
		{ id: "resources", label: "old resources" },
		{ id: "folders", label: "old folders" },
		{ id: "retained-extension", label: "Keep these fields" },
		{ id: "editor-settings", label: "old editor" },
		{ id: "models", label: "old models" },
	];
	expect(orderCreationGroups(groups, "pi").map((group) => group.id)).toEqual([
		"models",
		"editor-settings",
		"folders",
		"resources",
		"retained-extension",
	]);
	expect(orderCreationGroups(groups, "pi").at(-1)).toEqual(groups[2]);
});
