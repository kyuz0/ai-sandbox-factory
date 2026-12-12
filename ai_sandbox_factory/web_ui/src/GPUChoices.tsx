import { useId, useState } from "react";
import type { Field } from "./types";

export function GPUChoices({
	field,
	value,
	onChange,
}: {
	field: Field;
	value: string[];
	onChange: (value: string[]) => void;
}) {
	const id = useId();
	const [search, setSearch] = useState("");
	const [page, setPage] = useState(0);
	const rows = (field.choices || []).filter(([label, key]) =>
		`${label} ${key}`.toLocaleLowerCase().includes(search.toLocaleLowerCase()),
	);
	const current = Math.min(page, Math.max(0, Math.ceil(rows.length / 8) - 1));
	const shown = rows.slice(current * 8, (current + 1) * 8);
	const select = (keys: string[], enabled: boolean) =>
		onChange(
			enabled
				? [...new Set([...value, ...keys])]
				: value.filter((key) => !keys.includes(key)),
		);
	return (
		<fieldset
			className="multi-field gpu-choices"
			data-field="gpus"
			aria-describedby={`${id}-help`}
		>
			<legend>Select GPUs</legend>
			<p className="field-help" id={`${id}-help`}>
				{field.help}
			</p>
			{(field.choices || []).length > 8 ? (
				<input
					aria-label="Search GPUs"
					placeholder="Search GPUs…"
					value={search}
					onChange={(event) => {
						setSearch(event.target.value);
						setPage(0);
					}}
				/>
			) : null}
			<ul className="gpu-choice-list">
				{shown.map(([label, key]) => (
					<li key={key}>
						<label className="check-choice">
							<input
								type="checkbox"
								checked={value.includes(key)}
								onChange={(event) => select([key], event.target.checked)}
							/>
							<span>{label}</span>
						</label>
					</li>
				))}
			</ul>
			{!rows.length ? (
				<p>No matching GPUs. Saved selections are kept until you clear them.</p>
			) : null}
			<div className="group-actions">
				<button
					type="button"
					className="text-button"
					disabled={!shown.length}
					onClick={() =>
						select(
							shown.map(([, key]) => key),
							true,
						)
					}
				>
					Select shown
				</button>
				<button
					type="button"
					className="text-button"
					disabled={!value.length}
					onClick={() => onChange([])}
				>
					Clear all
				</button>
			</div>
			<p className="field-help" role="status">
				{rows.length ? `${current * 8 + 1}–${current * 8 + shown.length}` : "0"}{" "}
				of {rows.length} GPUs · {value.length} selected
			</p>
			{rows.length > 8 ? (
				<div className="group-actions">
					<button
						type="button"
						disabled={current === 0}
						onClick={() => setPage(current - 1)}
					>
						Previous
					</button>
					<button
						type="button"
						disabled={(current + 1) * 8 >= rows.length}
						onClick={() => setPage(current + 1)}
					>
						Next
					</button>
				</div>
			) : null}
		</fieldset>
	);
}
