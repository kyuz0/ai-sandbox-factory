import { useId, useState } from "react";
import { newID } from "./api";
import { DirectoryPicker } from "./DirectoryPicker";
import type { FolderGrant } from "./types";
import { useAddedRow } from "./useAddedRow";

function GrantRow({
	row,
	number,
	onChange,
	onRemove,
}: {
	row: FolderGrant;
	number: number;
	onChange: (row: FolderGrant) => void;
	onRemove: () => void;
}) {
	const id = useId();
	const [browsing, setBrowsing] = useState(false);
	const title = row.name.trim()
		? `/mnt/${row.name.trim()}`
		: `Additional folder ${number}`;
	return (
		<fieldset className="folder-grant">
			<legend>{title}</legend>
			<div className="field">
				<label htmlFor={`${id}-source`}>Folder on your computer</label>
				<input
					id={`${id}-source`}
					value={row.source}
					onChange={(event) => onChange({ ...row, source: event.target.value })}
				/>
				<button
					type="button"
					className="text-button"
					onClick={() => setBrowsing(true)}
				>
					Browse host folder…
				</button>
			</div>
			<div className="field">
				<label htmlFor={`${id}-name`}>Name under /mnt</label>
				<input
					id={`${id}-name`}
					value={row.name}
					onChange={(event) => onChange({ ...row, name: event.target.value })}
					aria-describedby={`${id}-name-help`}
				/>
				<p id={`${id}-name-help`} className="field-help">
					Leave empty to use the folder name.
				</p>
			</div>
			<label className="toggle-label">
				<input
					type="checkbox"
					role="switch"
					aria-checked={row.read_only}
					checked={row.read_only}
					onChange={(event) =>
						onChange({ ...row, read_only: event.target.checked })
					}
				/>
				<span>Read-only</span>
			</label>
			<p className="field-help">
				{row.read_only
					? "The agent can read files in this folder."
					: "The agent can read and change files in this folder."}
			</p>
			<button
				type="button"
				className="text-button"
				aria-label={`Remove ${title}, folder ${number}`}
				onClick={onRemove}
			>
				Remove {title}
			</button>
			{browsing ? (
				<DirectoryPicker
					initial={row.source}
					onCancel={() => setBrowsing(false)}
					onSelect={(source) => {
						onChange({ ...row, source });
						setBrowsing(false);
					}}
				/>
			) : null}
		</fieldset>
	);
}

export function FolderGrants({
	rows,
	onChange,
}: {
	rows: FolderGrant[];
	onChange: (rows: FolderGrant[]) => void;
}) {
	// Transfer each key across an immutable row edit. A recovered draft has new
	// objects and deliberately gets new owners for its row controls and pickers.
	const { list, adding } = useAddedRow(rows.length);
	const [keys] = useState(() => new WeakMap<FolderGrant, string>());
	function key(row: FolderGrant) {
		let id = keys.get(row);
		if (!id) {
			id = newID();
			keys.set(row, id);
		}
		return id;
	}
	return (
		<div className="folder-grants" ref={list}>
			{rows.map((row, index) => (
				<GrantRow
					key={key(row)}
					row={row}
					number={index + 1}
					onChange={(next) => {
						keys.set(next, key(row));
						onChange(
							rows.map((existing, position) =>
								position === index ? next : existing,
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
					onChange([...rows, { source: "", name: "", read_only: true }]);
				}}
			>
				Add host folder
			</button>
		</div>
	);
}
