import comparison from "../../browser_assets/network-modes.json";
import type { Control, Value } from "./types";
import "./NetworkComparison.css";

export const networkChoices = comparison.modes.map(
	({ label, id }): [string, string] => [label, id],
);

export function networkDescription(value: Value) {
	return comparison.modes.find((mode) => mode.id === value)?.description;
}

export function networkControls(controls: Control[], mode: Value | undefined) {
	return controls.flatMap((control) => {
		if (control.id !== "destinations") return [control];
		if (mode === "unrestricted") return [];
		if (mode === "public-web")
			return [
				{
					...control,
					fields: control.fields.filter(
						(field) => field.key !== "website_groups",
					),
				},
			];
		return [control];
	});
}

export function NetworkComparison() {
	return (
		<details className="network-comparison">
			<summary>Compare network modes</summary>
			<section
				aria-label="Network modes"
				// biome-ignore lint/a11y/noNoninteractiveTabindex: Keyboard users need to scroll the comparison in both directions.
				tabIndex={0}
			>
				<table aria-label="Access from the main sandbox">
					<thead>
						<tr>
							<th scope="col">Main sandbox</th>
							{comparison.modes.map((mode) => (
								<th scope="col" key={mode.id}>
									{mode.label}
								</th>
							))}
						</tr>
					</thead>
					<tbody>
						{comparison.rows.map(([label, ...cells]) => (
							<tr key={label}>
								<th scope="row">{label}</th>
								{cells.map((cell, index) => (
									<td key={comparison.modes[index].id}>{cell}</td>
								))}
							</tr>
						))}
					</tbody>
				</table>
			</section>
			<p className="field-help">{comparison.note}</p>
		</details>
	);
}
