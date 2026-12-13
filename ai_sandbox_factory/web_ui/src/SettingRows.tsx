import { ChevronDown } from "lucide-react";
import { useId, useRef, useState } from "react";
import { newID } from "./api";
import type { Field, RowColumn, RowScalar, SettingsRow } from "./types";
import { useAddedRow } from "./useAddedRow";

function Entry({
	field,
	row,
	number,
	onChange,
	onRemove,
}: {
	field: Field;
	row: SettingsRow;
	number: number;
	onChange: (row: SettingsRow) => void;
	onRemove: () => void;
}) {
	const id = useId();
	const inferredValues = useRef<Record<string, string>>({});
	const columns = field.columns || [];
	function change(column: RowColumn, value: RowScalar) {
		const next = { ...row, [column.key]: value };
		delete inferredValues.current[column.key];
		if (column.key === "url") {
			let host = "";
			try {
				host = new URL(String(value)).hostname.replace(/\.$/, "");
			} catch {
				/* Keep incomplete URL drafts. */
			}
			for (const choice of columns)
				if (choice.inferred_hosts) {
					const inferred = choice.inferred_hosts[host];
					if (
						!row[choice.key] ||
						row[choice.key] === inferredValues.current[choice.key]
					) {
						next[choice.key] =
							inferred || (host ? "" : (row[choice.key] ?? ""));
						inferredValues.current[choice.key] = inferred || "";
					}
				}
		}
		onChange(next);
	}
	function input(column: RowColumn) {
		if (
			column.visible_when &&
			!Object.entries(column.visible_when).every(
				([key, value]) => row[key] === value,
			)
		)
			return null;
		const value = row[column.key] ?? column.default ?? "";
		return (
			<div className="field" key={column.key}>
				{column.type === "checkbox" ? (
					<label className="toggle-label">
						<input
							type="checkbox"
							checked={Boolean(value)}
							onChange={(event) => change(column, event.target.checked)}
						/>
						<span>{column.label}</span>
					</label>
				) : (
					<>
						<label htmlFor={`${id}-${column.key}`}>{column.label}</label>
						{column.type === "select" ? (
							<select
								id={`${id}-${column.key}`}
								value={String(value)}
								onChange={(event) => change(column, event.target.value)}
							>
								{(column.choices || []).map(([label, key]) => (
									<option key={key} value={key}>
										{label}
									</option>
								))}
							</select>
						) : (
							<input
								id={`${id}-${column.key}`}
								value={String(value)}
								inputMode={column.type === "number" ? "numeric" : undefined}
								placeholder={column.placeholder}
								onChange={(event) => {
									const raw = event.target.value;
									change(
										column,
										column.type === "number" && /^\d+$/.test(raw)
											? Number(raw)
											: raw,
									);
								}}
							/>
						)}
					</>
				)}
			</div>
		);
	}
	const advanced = columns.filter((column) => column.advanced);
	return (
		<fieldset className="folder-grant">
			<legend>
				{field.row_label || "Row"} {number}
			</legend>
			{columns.filter((column) => !column.advanced).map(input)}
			{advanced.length ? (
				<details className="expand-group">
					<summary>
						<ChevronDown size={18} />
						Advanced options
					</summary>
					<div className="accordion-body">{advanced.map(input)}</div>
				</details>
			) : null}
			<button
				type="button"
				className="text-button"
				onClick={onRemove}
				aria-label={`Remove ${field.row_label || "row"} ${number}`}
			>
				Remove
			</button>
		</fieldset>
	);
}

export function SettingRows({
	field,
	rows,
	onChange,
}: {
	field: Field;
	rows: SettingsRow[];
	onChange: (rows: SettingsRow[]) => void;
}) {
	const { list, adding } = useAddedRow(rows.length);
	const [keys] = useState(() => new WeakMap<SettingsRow, string>());
	function key(row: SettingsRow) {
		let value = keys.get(row);
		if (!value) {
			value = newID();
			keys.set(row, value);
		}
		return value;
	}
	return (
		<div className="folder-grants" ref={list}>
			{rows.map((row, index) => (
				<Entry
					key={key(row)}
					field={field}
					row={row}
					number={index + 1}
					onChange={(next) => {
						keys.set(next, key(row));
						onChange(
							rows.map((prior, position) =>
								position === index ? next : prior,
							),
						);
					}}
					onRemove={() =>
						onChange(rows.filter((_, position) => position !== index))
					}
				/>
			))}
			<button
				type="button"
				onClick={() => {
					adding();
					onChange([
						...rows,
						Object.fromEntries(
							(field.columns || []).map((column) => [
								column.key,
								column.default ??
									(column.type === "checkbox"
										? false
										: (column.choices?.[0]?.[1] ?? "")),
							]),
						),
					]);
				}}
			>
				{field.add_label || "Add row"}
			</button>
		</div>
	);
}
