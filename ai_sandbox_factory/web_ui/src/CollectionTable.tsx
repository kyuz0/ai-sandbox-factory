import { type ReactNode, useEffect, useId, useRef, useState } from "react";

interface Row {
	id: string;
	name: string;
	description: string;
	version: string;
	versionDisplay?: ReactNode;
	details: [string, string][];
	actions: ReactNode;
	detailAction?: ReactNode;
	error?: string;
	attributes?: Record<string, string>;
}

/** Scan a collection first; inspect long descriptions and source metadata on demand. */
export function CollectionTable({
	label,
	rows,
	emptyMessage = "No items in this collection.",
	columnLabels = {
		name: "Name",
		description: "Description",
		version: "Version",
	},
	searchHint = "Name, description or source…",
	keepVersionOnNarrow = false,
	showSearch = true,
	variant = "full",
}: {
	label: string;
	rows: Row[];
	emptyMessage?: string;
	columnLabels?: { name: string; description: string; version: string };
	searchHint?: string;
	keepVersionOnNarrow?: boolean;
	showSearch?: boolean;
	variant?: "full" | "names";
}) {
	const id = useId();
	const [query, setQuery] = useState("");
	const [page, setPage] = useState(0);
	const [selected, setDetails] = useState<Row | null>(null);
	const currentDetails = selected
		? rows.find((row) => row.id === selected.id)
		: null;
	const lastDetails = useRef<Row | null>(null);
	useEffect(() => {
		if (currentDetails) lastDetails.current = currentDetails;
	}, [currentDetails]);
	const details = selected
		? currentDetails || lastDetails.current || selected
		: null;
	const dialog = useRef<HTMLDialogElement>(null);
	const trigger = useRef<HTMLButtonElement | null>(null);
	const search = useRef<HTMLInputElement>(null);
	const filtered = rows.filter((row) =>
		[
			row.name,
			row.description,
			row.version,
			...row.details.map(([, value]) => value),
		]
			.join("\n")
			.toLocaleLowerCase()
			.includes(query.trim().toLocaleLowerCase()),
	);
	const pages = Math.max(1, Math.ceil(filtered.length / 25));
	const current = Math.min(page, pages - 1);
	useEffect(() => {
		setPage((previous) => Math.min(previous, pages - 1));
	}, [pages]);
	useEffect(() => {
		if (selected) dialog.current?.showModal();
		else if (trigger.current) {
			(trigger.current.isConnected ? trigger.current : search.current)?.focus({
				preventScroll: true,
			});
			trigger.current = null;
		}
	}, [selected]);
	return (
		<>
			{showSearch || query ? (
				<div className="collection-tools">
					<label htmlFor={`${id}-search`}>
						<span>Search {label}</span>
						<input
							ref={search}
							id={`${id}-search`}
							type="search"
							value={query}
							placeholder={searchHint}
							onChange={(event) => {
								setQuery(event.target.value);
								setPage(0);
							}}
						/>
					</label>
					<span role="status">
						{filtered.length
							? `${current * 25 + 1}–${Math.min((current + 1) * 25, filtered.length)}`
							: "0"}{" "}
						of {filtered.length}{" "}
						{query.trim() ? `matching (${rows.length} total)` : "items"}
					</span>
				</div>
			) : null}
			<div
				className={`table-wrap collection-table${keepVersionOnNarrow ? " collection-status-table" : ""}`}
			>
				<table aria-label={label}>
					<thead>
						<tr>
							<th scope="col">{columnLabels.name}</th>
							{variant === "full" && (
								<>
									<th scope="col" className="collection-description">
										{columnLabels.description}
									</th>
									<th scope="col" className="collection-version">
										{columnLabels.version}
									</th>
									<th scope="col">Actions</th>
								</>
							)}
						</tr>
					</thead>
					<tbody>
						{filtered.slice(current * 25, (current + 1) * 25).map((row) => (
							<tr key={row.id} {...row.attributes}>
								<th scope="row">
									<button
										type="button"
										className="collection-name"
										aria-label={`${row.name}, view details`}
										onClick={(event) => {
											trigger.current = event.currentTarget;
											lastDetails.current = row;
											setDetails(row);
										}}
									>
										{row.name}
									</button>
									{row.error ? (
										<span className="collection-error">Needs attention</span>
									) : null}
								</th>
								{variant === "full" && (
									<>
										<td className="collection-description">
											{!row.error && row.description.length > 160
												? `${row.description.slice(0, 157)}…`
												: row.description}
										</td>
										<td className="collection-version">
											{row.versionDisplay ?? row.version}
										</td>
										<td>
											<div className="collection-row-actions">
												{row.actions}
											</div>
										</td>
									</>
								)}
							</tr>
						))}
					</tbody>
				</table>
			</div>
			{!filtered.length ? (
				<p className="quiet">
					{rows.length
						? "No matching items. Change your search to see more."
						: emptyMessage}
				</p>
			) : null}
			{pages > 1 ? (
				<nav className="collection-pages" aria-label={`${label} pages`}>
					<button
						type="button"
						disabled={current === 0}
						onClick={() => setPage(current - 1)}
					>
						Previous page
					</button>
					<span>
						Page {current + 1} of {pages}
					</span>
					<button
						type="button"
						disabled={current === pages - 1}
						onClick={() => setPage(current + 1)}
					>
						Next page
					</button>
				</nav>
			) : null}
			{details ? (
				<dialog
					ref={dialog}
					className="modal collection-details"
					aria-labelledby={`${id}-details-title`}
					onCancel={(event) => {
						event.preventDefault();
						event.stopPropagation();
						setDetails(null);
					}}
				>
					<header className="modal-heading">
						<h2 id={`${id}-details-title`}>{details.name}</h2>
						<button type="button" onClick={() => setDetails(null)}>
							Close details
						</button>
					</header>
					<section
						className="modal-body"
						aria-label="Item details"
						// biome-ignore lint/a11y/noNoninteractiveTabindex: The scrollable details must be keyboard accessible.
						tabIndex={0}
					>
						{!currentDetails ? (
							<p role="status">
								This item is no longer in the current collection. These are its
								previously loaded details.
							</p>
						) : null}
						<p>{details.description}</p>
						<dl>
							{details.details
								.filter(([, value]) => value)
								.map(([key, value]) => (
									<div key={key}>
										<dt>{key}</dt>
										<dd>{value}</dd>
									</div>
								))}
						</dl>
						{details.detailAction}
					</section>
				</dialog>
			) : null}
		</>
	);
}
