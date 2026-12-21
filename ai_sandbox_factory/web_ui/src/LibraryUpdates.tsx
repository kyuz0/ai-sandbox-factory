import { useState } from "react";
import { api } from "./api";
import { CollectionTable } from "./CollectionTable";
import type { Inventory, LibraryItem } from "./types";

export function LibraryUpdates({
	inventory,
	sandbox,
	refresh,
	fetchSource,
	review,
	busy,
}: {
	inventory: Inventory | null;
	sandbox?: string;
	refresh: () => Promise<void>;
	fetchSource: (item: LibraryItem) => void;
	review: (name: string, skill: boolean) => void;
	busy: boolean;
}) {
	const [pending, setPending] = useState(false);
	const [filter, setFilter] = useState(sandbox || "");
	const [error, setError] = useState("");
	const result = inventory?.library;
	const [draft, setDraft] = useState<string | null>(null);
	const [saving, setSaving] = useState(false);
	const hours = draft ?? String(result?.hours ?? "");
	async function save() {
		setSaving(true);
		setError("");
		try {
			await api("/api/library/schedule", { hours: Number(hours) });
			await refresh();
			setDraft(null);
		} catch (reason) {
			setError(String(reason));
		} finally {
			setSaving(false);
		}
	}
	const checking = pending || result?.checking;
	async function check() {
		setPending(true);
		setError("");
		try {
			await api("/api/library/check", {});
			await refresh();
		} catch (reason) {
			setError(String(reason));
		} finally {
			setPending(false);
		}
	}
	const rows = (result?.items || []).filter(
		(item) => !filter || item.installed.includes(filter),
	);
	return (
		<>
			<div className="library-toolbar">
				<h2>Source checks</h2>
				<button
					type="button"
					className="primary"
					disabled={checking}
					onClick={() => void check()}
				>
					{checking ? "Checking…" : "Check now"}
				</button>
			</div>
			<form
				className="library-toolbar library-schedule"
				onSubmit={(event) => {
					event.preventDefault();
					void save();
				}}
			>
				<div className="field">
					<label htmlFor="library-hours">Check every (hours)</label>
					<input
						id="library-hours"
						type="number"
						required
						min={0}
						step={1}
						aria-describedby="library-frequency"
						value={hours}
						disabled={saving}
						onChange={(event) => setDraft(event.target.value)}
					/>
				</div>
				<button type="submit" disabled={saving || draft === null}>
					{saving ? "Saving…" : "Save interval"}
				</button>
				<span role="status" id="library-frequency">
					{result?.hours === undefined
						? "Loading schedule…"
						: result.hours === 0
							? "Manual checks only"
							: `Every ${result.hours} ${result.hours === 1 ? "hour" : "hours"}`}{" "}
					{result?.hours ? "· Set 0 for manual checks only." : ""}
				</span>
			</form>
			<p>
				Fetching a change updates the Library. Review each sandbox separately
				before applying it.
			</p>
			{filter && (
				<p>
					Showing packages used by <strong>{filter}</strong>{" "}
					<button type="button" onClick={() => setFilter("")}>
						Show all
					</button>
				</p>
			)}
			{error && (
				<div role="alert">
					{error}{" "}
					<button type="button" onClick={() => setError("")}>
						Dismiss
					</button>
				</div>
			)}
			{result?.error && <p role="alert">{result.error}</p>}
			<CollectionTable
				label="Library updates"
				keepVersionOnNarrow
				columnLabels={{
					name: "Package",
					description: "Sandboxes",
					version: "Source status",
				}}
				searchHint="Package, sandbox or status…"
				emptyMessage={
					checking
						? "Checking registered sources…"
						: "No registered packages to check."
				}
				rows={rows.map((item) => {
					const different = item.different.filter(
						(name) => !filter || name === filter,
					);
					const target = different.length === 1 ? different[0] : null;
					const label = {
						profile: "Profile",
						provider: "Provider",
						skill: "Skill",
					}[item.kind];
					const when = (time: number | null) =>
						time ? new Date(time * 1000).toLocaleString() : "Never";
					const status = item.sources.map(
						(entry, i) => (i ? "Dependency: " : "") + entry.label,
					);
					const list = (names: string[]) => names.join(", ") || "None";
					const summary = different.length
						? `Library differs for ${list(different)}`
						: item.installed.length
							? `Used by ${list(item.installed)}`
							: "Not in use";
					return {
						id: `${item.kind}:${item.key}`,
						name: `${label} · ${item.name}`,
						description: summary,
						version: status.join(" · "),
						details: [
							["Used by", list(item.installed)],
							["Library differs", list(item.different)],
							["Independent copies", list(item.protected)],
							...item.sources.map((entry, i): [string, string] => [
								i ? "Dependency" : "Source",
								status[i] +
									" · Last checked " +
									when(entry.checked) +
									" · Last successful check " +
									when(entry.success),
							]),
						],
						actions: (
							<>
								{item.available && (
									<button
										type="button"
										disabled={busy}
										onClick={() => fetchSource(item)}
									>
										{item.kind === "skill" ? "Open Skills" : "Fetch…"}
									</button>
								)}
								{target && (
									<button
										type="button"
										disabled={
											busy ||
											!inventory?.sandboxes.find((row) => row.name === target)
												?.instance
										}
										onClick={() => review(target, item.kind === "skill")}
									>
										{item.kind === "skill" ? "Settings" : "Review"} · {target}
									</button>
								)}
								{different.length > 1 && (
									<select
										aria-label={`Review sandbox for ${item.name}`}
										value=""
										onChange={(event) => setFilter(event.target.value)}
									>
										<option value="">Choose sandbox…</option>
										{different.map((name) => (
											<option key={name}>{name}</option>
										))}
									</select>
								)}
							</>
						),
					};
				})}
			/>
		</>
	);
}
