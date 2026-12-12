import { useEffect, useRef, useState } from "react";
import { api, type LibrarySubmission, newID } from "./api";
import { type Skill, type SkillPage, SkillRows } from "./SkillRows";
import type { Draft, Job, Values } from "./types";

interface Discovery {
	id: string;
	source: string;
	ref: string;
	rows: Skill[];
}

export type FindSkills = (
	body: LibrarySubmission["body"],
	title: string,
) => Promise<Job>;

export function SettingsSkills({
	values,
	update,
	submit,
	jobs,
}: {
	values: Values;
	update: (values: Values) => void;
	submit: FindSkills;
	jobs: Job[];
}) {
	const source = String(values.source ?? "");
	const ref = String(values.ref ?? "");
	const id = String(values.discovery ?? "");
	const selected = (values.selected ?? []) as string[];
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState("");
	const [found, setFound] = useState<Discovery | null>(null);
	const [view, setView] = useState<SkillPage>({ query: "", page: 0 });
	const [retry, setRetry] = useState(0);
	const [submitted, setSubmitted] = useState<{
		job: Job;
		inventory: Job[];
	} | null>(null);
	const [expanded, setExpanded] = useState(Boolean(source || ref || id));
	function changeSource(source: string, ref: string) {
		update(source || ref ? { source, ref } : {});
	}
	const active = useRef(false);
	useEffect(() => {
		active.current = true;
		return () => {
			active.current = false;
		};
	}, []);
	const status =
		jobs.find((job) => job.id === id)?.status ??
		(submitted?.job.id === id && submitted.inventory === jobs
			? submitted.job.status
			: undefined);
	const pending = Boolean(
		id && (status === "running" || status === "admitted"),
	);
	useEffect(() => {
		if (retry > 0) setError("");
		setFound(null);
		setView({ query: "", page: 0 });
		if (!id) {
			setError("");
			return;
		}
		if (pending) return;
		const owner = new AbortController();
		void api<Discovery>(
			`/api/library/skills/discoveries/${id}`,
			undefined,
			owner.signal,
		)
			.then((data) => {
				if (owner.signal.aborted) return;
				if (
					data.id !== id ||
					data.source !== source.trim() ||
					data.ref !== ref.trim()
				)
					throw new Error(
						"The result belongs to a different source. Find skills again.",
					);
				setError("");
				setFound(data);
			})
			.catch((reason) => {
				if (!owner.signal.aborted) setError(String(reason));
			});
		return () => owner.abort();
	}, [id, source, ref, pending, retry]);
	async function find() {
		setBusy(true);
		setError("");
		try {
			const draft = await api<Draft>("/api/library/draft", {
				id: newID(),
				revision: 0,
				values: { kind: "skill", action: "discover", source, ref },
			});
			const review = await api<{
				id: string;
				title: string;
				confirmation: string;
			}>("/api/library/review", { draft: draft.id, revision: draft.revision });
			if (!active.current) return;
			if (review.confirmation)
				throw new Error(
					"Skill discovery unexpectedly requires confirmation. Check the source in Library.",
				);
			const job = await submit(
				{
					review: review.id,
					invocation: newID(),
					confirmation: review.confirmation,
				},
				review.title,
			);
			if (active.current) setSubmitted({ job, inventory: jobs });
			update({ source, ref, discovery: job.id, selected: [] });
		} catch (reason) {
			setError(String(reason));
		} finally {
			setBusy(false);
		}
	}

	return (
		<details
			className="settings-panel"
			open={expanded}
			onToggle={(e) => setExpanded(e.currentTarget.open)}
		>
			<summary>Add skills from source</summary>
			<fieldset disabled={busy}>
				<label className="field">
					<span>Git repository URL or folder on this computer</span>
					<input
						type="text"
						value={source}
						disabled={Boolean(id)}
						onChange={(e) => changeSource(e.target.value, ref)}
					/>
				</label>
				<label className="field">
					<span>Branch, tag or commit (optional)</span>
					<input
						type="text"
						value={ref}
						disabled={Boolean(id)}
						onChange={(e) => changeSource(source, e.target.value)}
					/>
				</label>
				{!id ? (
					<button
						type="button"
						disabled={!source.trim()}
						onClick={() => void find()}
					>
						Find skills
					</button>
				) : null}
				{busy || pending ? <p role="status">Finding skills…</p> : null}
				{error ? (
					<p role="alert" className="error">
						{error}
					</p>
				) : null}
				{id && error ? (
					<button type="button" onClick={() => setRetry(retry + 1)}>
						Reload result
					</button>
				) : null}
				{found && found.id === id ? (
					<>
						<p>
							Apply adds the selected skills to this sandbox and the Library.
						</p>
						<SkillRows
							rows={found.rows}
							source={source}
							gitRef={ref}
							view={view}
							setView={setView}
							selection={{
								selected,
								busy,
								change: (ids) => update({ ...values, selected: ids }),
							}}
						/>
					</>
				) : null}
				{id ? (
					<button type="button" onClick={() => update({ source, ref })}>
						Clear results and selection
					</button>
				) : null}
				{source || ref || id ? (
					<button type="button" onClick={() => update({})}>
						Remove source from draft
					</button>
				) : null}
			</fieldset>
		</details>
	);
}
