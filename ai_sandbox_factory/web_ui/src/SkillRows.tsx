import { CircleCheck, CircleX } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import "./SkillRows.css";

export interface Skill {
	id: string;
	name: string;
	description: string;
	source?: string;
	folder: string;
	ref?: string | null;
	commit: string;
	digest?: string;
	context_digest?: string;
	error?: string;
}

export function version(row: Skill) {
	if (row.commit && row.commit !== "local")
		return `Git commit ${row.commit.slice(0, 12)}`;
	const digest = row.context_digest || row.digest;
	return digest ? `Local snapshot ${digest.slice(0, 12)}` : "Unavailable";
}

function ReviewVersion({ row }: { row?: Skill | null }) {
	if (!row) return <>Not installed</>;
	const git = row.commit && row.commit !== "local";
	const digest = git ? row.commit : row.context_digest || row.digest;
	if (!digest) return <>Unavailable</>;
	return (
		<>
			{git ? "Git" : "Local"}
			<span className="skill-version-extra">
				{git ? " commit" : " snapshot"}
			</span>{" "}
			{digest.slice(0, 8)}
			<span className="skill-version-extra">{digest.slice(8, 12)}</span>
		</>
	);
}

export type SkillPage = { query: string; page: number };
type Selection = {
	selected: string[];
	busy: boolean;
	change: (ids: string[]) => void;
};
export function SkillRows({
	rows,
	view,
	setView,
	source,
	gitRef,
	selection,
	before,
	removing = false,
}: {
	rows: Skill[];
	source: string;
	gitRef: string;
	view: SkillPage;
	setView: (next: SkillPage) => void;
	selection?: Selection;
	before?: Record<string, Skill | null>;
	removing?: boolean;
}) {
	const uid = useId();
	const [detailId, setDetailId] = useState<string | null>(null);
	const dialog = useRef<HTMLDialogElement>(null);
	const trigger = useRef<HTMLButtonElement>(null);
	const search = useRef<HTMLInputElement>(null);
	const detail = rows.find((row) => row.id === detailId);
	const previous = detail && before?.[detail.id];
	useEffect(() => {
		if (detailId) {
			if (dialog.current && !dialog.current.open) dialog.current.showModal();
		} else if (trigger.current) {
			(trigger.current.isConnected ? trigger.current : search.current)?.focus({
				preventScroll: true,
			});
			trigger.current = null;
		}
	}, [detailId]);
	const query = view.query.trim().toLocaleLowerCase();
	const matches = rows.filter((row) =>
		[
			row.name,
			row.description,
			row.folder,
			row.source || source,
			row.ref || gitRef,
		].some((value) => value?.toLocaleLowerCase().includes(query)),
	);
	const pages = Math.max(1, Math.ceil(matches.length / 25));
	const page = Math.min(view.page, pages - 1);
	const visible = matches.slice(page * 25, (page + 1) * 25);
	const eligible = visible.filter((row) => !row.error).map((row) => row.id);
	const tableName = selection ? "Found skills" : "Reviewed skills";
	function inspect(id: string, button: HTMLButtonElement) {
		trigger.current = button;
		setDetailId(id);
	}
	function select(ids: string[], include: boolean) {
		if (!selection) return;
		selection.change(
			include
				? [...new Set([...selection.selected, ...ids])]
				: selection.selected.filter((id) => !ids.includes(id)),
		);
	}
	return (
		<>
			<div className="collection-tools skill-options">
				<label>
					<span>Filter {selection ? "found skills" : "reviewed skills"}</span>
					<input
						type="search"
						ref={search}
						value={view.query}
						placeholder="Name, description or folder…"
						onChange={(event) =>
							setView({ query: event.target.value, page: 0 })
						}
					/>
				</label>
				{selection && (
					<div className="group-actions">
						<button
							type="button"
							disabled={
								selection.busy ||
								!eligible.some((id) => !selection.selected.includes(id))
							}
							onClick={() => select(eligible, true)}
						>
							Select this page
						</button>
						<button
							type="button"
							disabled={
								selection.busy ||
								!eligible.some((id) => selection.selected.includes(id))
							}
							onClick={() => select(eligible, false)}
						>
							Clear this page
						</button>
					</div>
				)}
			</div>
			<div className="skill-counts" role="status">
				<span>
					{matches.length
						? `${page * 25 + 1}–${Math.min((page + 1) * 25, matches.length)}`
						: "0"}{" "}
					of {matches.length}{" "}
					{query ? `matching skills (${rows.length} total)` : "skills"}
				</span>
				{selection && <span>{selection.selected.length} selected</span>}
			</div>
			{matches.length ? (
				<div
					className={
						selection
							? "table-wrap collection-table skill-rows"
							: "table-wrap collection-table skill-rows skill-review-rows"
					}
				>
					<table aria-label={tableName}>
						<thead>
							<tr>
								<th scope="col">Skill</th>
								<th scope="col">
									{selection ? "Validation" : "Version change"}
								</th>
								{selection && <th scope="col">Details</th>}
							</tr>
						</thead>
						<tbody>
							{visible.map((row) => (
								<tr key={row.id} data-skill-row={row.id}>
									<th scope="row">
										{selection ? (
											<label className="skill-choice">
												<input
													type="checkbox"
													checked={selection.selected.includes(row.id)}
													disabled={selection.busy || !!row.error}
													onChange={(event) =>
														select([row.id], event.target.checked)
													}
												/>{" "}
												<span>{row.name}</span>
											</label>
										) : (
											<button
												type="button"
												className="collection-name"
												aria-label={`${row.name}, view details`}
												aria-haspopup="dialog"
												onClick={(event) =>
													inspect(row.id, event.currentTarget)
												}
											>
												{row.name}
											</button>
										)}
									</th>
									<td>
										{selection ? (
											<span
												className={
													row.error
														? "skill-validation invalid"
														: "skill-validation"
												}
											>
												{row.error ? (
													<CircleX size={16} aria-hidden="true" />
												) : (
													<CircleCheck size={16} aria-hidden="true" />
												)}
												{row.error ? "Invalid" : "Valid"}
											</span>
										) : (
											<div className="skill-version-change">
												<span>
													Current · <ReviewVersion row={before?.[row.id]} />
												</span>
												<strong>
													{removing ? "Removing" : "Proposed"} ·{" "}
													<ReviewVersion row={row} />
												</strong>
											</div>
										)}
									</td>
									{selection && (
										<td>
											<button
												type="button"
												aria-haspopup="dialog"
												aria-label="View details"
												onClick={(event) =>
													inspect(row.id, event.currentTarget)
												}
											>
												View<span className="skill-details-word"> details</span>
											</button>
										</td>
									)}
								</tr>
							))}
						</tbody>
					</table>
				</div>
			) : (
				<p>No skills match this filter.</p>
			)}
			{pages > 1 && (
				<nav className="collection-pages" aria-label={`${tableName} pages`}>
					<button
						type="button"
						disabled={page === 0}
						onClick={() => setView({ ...view, page: page - 1 })}
					>
						Previous page
					</button>
					<span>
						Page {page + 1} of {pages}
					</span>
					<button
						type="button"
						disabled={page === pages - 1}
						onClick={() => setView({ ...view, page: page + 1 })}
					>
						Next page
					</button>
				</nav>
			)}
			{detail && (
				<dialog
					ref={dialog}
					className="modal collection-details skill-detail"
					aria-labelledby={`${uid}-title`}
					onCancel={(event) => {
						event.preventDefault();
						setDetailId(null);
					}}
				>
					<header className="modal-heading">
						<h2 id={`${uid}-title`}>{detail.name}</h2>
						<button type="button" onClick={() => setDetailId(null)}>
							Close details
						</button>
					</header>
					<section
						className="modal-body"
						aria-label="Item details"
						// biome-ignore lint/a11y/noNoninteractiveTabindex: The scrollable details must be keyboard accessible.
						tabIndex={0}
					>
						{detail.description && <p>{detail.description}</p>}
						{detail.error && <p className="error">{detail.error}</p>}
						<dl>
							{[
								["Source", detail.source || source],
								["Folder", detail.folder],
								["Git ref", detail.ref || gitRef || "Default"],
								["Commit", detail.commit === "local" ? "" : detail.commit],
								["File digest", detail.digest],
								["Snapshot digest", detail.context_digest],
								[
									"Current version",
									before && (previous ? version(previous) : "Not installed"),
								],
								[
									"Current revision",
									previous &&
										(previous.commit === "local"
											? previous.context_digest || previous.digest
											: previous.commit),
								],
								[
									removing ? "Removing" : "Proposed version",
									before && version(detail),
								],
							]
								.filter(([, value]) => value)
								.map(([label, value]) => (
									<div key={label}>
										<dt>{label}</dt>
										<dd>{value}</dd>
									</div>
								))}
						</dl>
					</section>
				</dialog>
			)}
		</>
	);
}
