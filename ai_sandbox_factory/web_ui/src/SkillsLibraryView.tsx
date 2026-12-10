import { FolderOpen, LoaderCircle, Plus, RefreshCw } from "lucide-react";
import {
	type RefObject,
	useCallback,
	useEffect,
	useRef,
	useState,
} from "react";
import { api, type LibrarySubmission, newID } from "./api";
import { CollectionTable } from "./CollectionTable";
import { DirectoryPicker } from "./DirectoryPicker";
import { DraftQueue } from "./draftQueue";
import { DiscardDialog } from "./SettingsView";
import { type Skill, type SkillPage, SkillRows, version } from "./SkillRows";
import type { Draft, Job } from "./types";
import { useFooterSpace } from "./useFooterSpace";

interface Values {
	[key: string]: string | string[];
	kind: string;
	action: string;
	source: string;
	ref: string;
	discovery: string;
	selected: string[];
	entry: string;
	name: string;
}
interface Discovery {
	id: string;
	source: string;
	ref: string;
	created: number;
	rows: Skill[];
}
interface Metadata {
	skills: Skill[];
	discoveries: Omit<Discovery, "rows">[];
	discovery_errors: string[];
	drafts: { id: string; revision: number; label: string }[];
}
interface Review {
	id: string;
	title: string;
	values: Values;
	rows: Skill[];
	before: Record<string, Skill | null>;
	notes: string[];
	kept: string[];
	confirmation: string;
}
const initial = (): Values => ({
	kind: "skill",
	action: "discover",
	source: "",
	ref: "",
	discovery: "",
	selected: [],
	entry: "",
	name: "",
});
export function SkillsLibraryView({
	guard,
	onJob,
	onJobs,
	initialDiscovery,
	submitLibrary,
	pendingSubmission,
}: {
	guard: RefObject<(() => Promise<void>) | null>;
	onJob: (job: Job) => void;
	onJobs: () => void;
	initialDiscovery?: string;
	pendingSubmission: LibrarySubmission | null;
	submitLibrary: (
		body: LibrarySubmission["body"],
		title: string,
	) => Promise<Job>;
}) {
	const [data, setData] = useState<Metadata | null>(null);
	const [discovery, setDiscovery] = useState<Discovery | null>(null);
	const [editing, setEditing] = useState(false);
	const [values, setValues] = useState(initial);
	const snapshot = useRef(values);
	const [identity, setIdentity] = useState({ id: newID(), revision: 0 });
	const [saving, setSaving] = useState(false);
	const [saveError, setSaveError] = useState("");
	const [error, setError] = useState("");
	const [busy, setBusy] = useState(false);
	const [loading, setLoading] = useState(false);
	const [review, setReview] = useState<Review | null>(null);
	const [confirmation, setConfirmation] = useState("");
	const [candidatePage, setCandidatePage] = useState<SkillPage>({
		query: "",
		page: 0,
	});
	const [reviewPage, setReviewPage] = useState<SkillPage>({
		query: "",
		page: 0,
	});
	const [browsing, setBrowsing] = useState(false);
	const [discard, setDiscard] = useState(false);
	const live = useRef(true);
	const metadataRequest = useRef(0);
	const choiceRequest = useRef(0);
	const invocation = useRef(newID());
	const unconfirmed = pendingSubmission?.body.invocation === invocation.current;
	const footer = useFooterSpace(editing);
	const queue = useRef<DraftQueue | null>(null);
	if (!queue.current)
		queue.current = new DraftQueue(
			identity,
			(id, sections) =>
				api<Draft>("/api/library/draft", { ...id, values: sections[0].values }),
			(status) => {
				if (live.current) {
					setIdentity(status.identity);
					setSaving(status.saving);
					setSaveError(status.error);
				}
			},
		);
	const writer = queue.current;
	const flush = useCallback(() => writer.flush(), [writer]);
	guard.current = flush;
	const refresh = useCallback(async () => {
		const owner = ++metadataRequest.current;
		setLoading(true);
		try {
			const value = await api<Metadata>("/api/library/skills");
			if (live.current && owner === metadataRequest.current) {
				setData(value);
				setError("");
			}
		} catch (reason) {
			if (live.current && owner === metadataRequest.current)
				setError(String(reason));
		} finally {
			if (live.current && owner === metadataRequest.current) setLoading(false);
		}
	}, []);

	const open = useCallback(
		async (next: Values, draft?: Draft, prefetched?: Discovery) => {
			const owner = ++choiceRequest.current;
			setBusy(true);
			setError("");
			try {
				await writer.flush();
				const found =
					next.action === "install"
						? prefetched ||
							(await api<Discovery>(
								`/api/library/skills/discoveries/${next.discovery}`,
							))
						: null;
				if (!live.current || owner !== choiceRequest.current) return;
				writer.adopt(
					draft
						? { id: draft.id, revision: draft.revision }
						: { id: newID(), revision: 0 },
				);
				snapshot.current = next;
				setValues(next);
				setDiscovery(found);
				setEditing(true);
				setReview(null);
				setConfirmation("");
				invocation.current = newID();
				setCandidatePage({ query: "", page: 0 });
			} catch (reason) {
				if (live.current && owner === choiceRequest.current)
					setError(String(reason));
			} finally {
				if (live.current && owner === choiceRequest.current) setBusy(false);
			}
		},
		[writer],
	);
	const openDiscovery = useCallback(
		async (id: string) => {
			const owner = ++choiceRequest.current;
			setBusy(true);
			setError("");
			try {
				await writer.flush();
				const found = await api<Discovery>(
					`/api/library/skills/discoveries/${id}`,
				);
				if (!live.current || owner !== choiceRequest.current) return;
				await open(
					{
						...initial(),
						action: "install",
						discovery: id,
						source: found.source,
						ref: found.ref,
					},
					undefined,
					found,
				);
			} catch (reason) {
				if (live.current && owner === choiceRequest.current)
					setError(String(reason));
			} finally {
				if (live.current && owner === choiceRequest.current) setBusy(false);
			}
		},
		[writer, open],
	);
	useEffect(() => {
		live.current = true;
		void refresh();
		if (initialDiscovery) void openDiscovery(initialDiscovery);
		function protect(event: BeforeUnloadEvent) {
			if (writer.pending || writer.failure) {
				event.preventDefault();
				event.returnValue = "";
			}
		}
		window.addEventListener("beforeunload", protect);
		return () => {
			live.current = false;
			metadataRequest.current += 1;
			choiceRequest.current += 1;
			if (guard.current === flush) guard.current = null;
			window.removeEventListener("beforeunload", protect);
		};
	}, [writer, refresh, openDiscovery, initialDiscovery, guard, flush]);
	function change(next: Values) {
		snapshot.current = next;
		setValues(next);
		setReview(null);
		writer.queue([{ section: "library", values: next }]);
	}
	async function recover(id: string) {
		const owner = ++choiceRequest.current;
		setBusy(true);
		setError("");
		try {
			await writer.flush();
			const draft = await api<Draft & { name: string }>(`/api/drafts/${id}`);
			if (!live.current || owner !== choiceRequest.current) return;
			if (
				draft.name !== "@library" ||
				draft.sections.length !== 1 ||
				draft.sections[0].values.kind !== "skill"
			)
				throw new Error(
					"This is not a Skills Library draft. Its saved contents are kept.",
				);
			await open(draft.sections[0].values as Values, draft);
		} catch (reason) {
			if (live.current && owner === choiceRequest.current)
				setError(String(reason));
		} finally {
			if (live.current && owner === choiceRequest.current) setBusy(false);
		}
	}
	async function getReview() {
		if (!writer.identity.revision)
			writer.queue([{ section: "library", values: snapshot.current }]);
		await writer.flush();
		return await api<Review>("/api/library/review", {
			draft: writer.identity.id,
			revision: writer.identity.revision,
		});
	}
	async function submit(prepared: Review) {
		const job = await submitLibrary(
			{
				review: prepared.id,
				invocation: invocation.current,
				confirmation,
			},
			prepared.title,
		);
		if (live.current) {
			onJob(job);
		}
	}
	async function primary() {
		setBusy(true);
		setError("");
		try {
			if (review) await submit(review);
			else {
				const prepared = await getReview();
				if (!live.current) return;
				setReviewPage({ query: "", page: 0 });
				setReview(prepared);
				invocation.current = newID();
				if (prepared.values.action === "discover") await submit(prepared);
			}
		} catch (reason) {
			if (live.current) {
				setError(String(reason));
			}
		} finally {
			if (live.current) setBusy(false);
		}
	}
	async function back() {
		setBusy(true);
		try {
			await writer.flush();
			if (live.current) {
				setEditing(false);
				setReview(null);
				await refresh();
			}
		} catch (reason) {
			if (live.current) setError(String(reason));
		} finally {
			if (live.current) setBusy(false);
		}
	}
	async function discardDraft() {
		setBusy(true);
		try {
			await writer.flush();
			if (writer.identity.revision)
				await api(`/api/drafts/${writer.identity.id}/discard`, {
					revision: writer.identity.revision,
				});
			if (live.current) {
				writer.adopt({ id: newID(), revision: 0 });
				setDiscard(false);
				setEditing(false);
				await refresh();
			}
		} catch (reason) {
			if (live.current) setError(String(reason));
		} finally {
			if (live.current) setBusy(false);
		}
	}
	const candidates = discovery?.rows || [];
	const label =
		values.action === "discover"
			? "Find and validate skills"
			: values.action === "remove"
				? "Remove Library skill"
				: "Install selected skills";
	return (
		<div
			className={editing ? "skills-library settings-page" : "skills-library"}
		>
			{data?.discovery_errors.length ? (
				<p className="error" role="alert">
					{data.discovery_errors[0]}
				</p>
			) : null}
			{error ? (
				<div className="error" role="alert">
					{error}
				</div>
			) : null}
			{saveError ? (
				<div className="error" role="alert">
					<p>{saveError}</p>
					<button type="button" onClick={() => writer.retry()}>
						Retry saving
					</button>
					<button type="button" onClick={() => writer.fork(newID())}>
						Save as new draft
					</button>
				</div>
			) : null}
			{editing ? (
				<>
					<button
						type="button"
						className="breadcrumb"
						disabled={busy || unconfirmed}
						onClick={() => void back()}
					>
						Skills Library
					</button>
					<h2>
						{review
							? label
							: values.action === "install"
								? "Choose skills to install"
								: label}
					</h2>
					{review ? (
						<>
							<section className="form-section">
								<h3>Selected action</h3>
								<p>{review.values.source || review.values.name}</p>
								{review.values.ref ? <p>Git ref: {review.values.ref}</p> : null}
								{review.rows.length > 0 && (
									<SkillRows
										key={review.id}
										rows={review.rows}
										source={review.values.source}
										gitRef={review.values.ref}
										before={review.before}
										view={reviewPage}
										setView={setReviewPage}
										removing={values.action === "remove"}
									/>
								)}
							</section>
							<section className="form-section">
								<h3>What will happen</h3>
								{review.notes.map((line) => (
									<p key={line}>{line}</p>
								))}
								{review.kept.map((line) => (
									<p key={line}>{line}</p>
								))}
							</section>
							{review.confirmation ? (
								<div className="field">
									<label htmlFor="skill-confirmation">
										Type {review.confirmation} to remove this exact Library
										entry
									</label>
									<input
										id="skill-confirmation"
										value={confirmation}
										disabled={busy || unconfirmed}
										onChange={(event) => setConfirmation(event.target.value)}
									/>
								</div>
							) : null}
						</>
					) : values.action === "discover" ? (
						<fieldset disabled={busy} className="form-section">
							<h3>Skill source</h3>
							<div className="field">
								<label htmlFor="skill-source">Git URL or local folder</label>
								<input
									id="skill-source"
									value={values.source}
									onChange={(event) =>
										change({ ...snapshot.current, source: event.target.value })
									}
								/>
								<button
									type="button"
									className="text-button"
									onClick={() => setBrowsing(true)}
								>
									<FolderOpen size={18} /> Browse source folder…
								</button>
							</div>
							<div className="field">
								<label htmlFor="skill-ref">Git ref (optional)</label>
								<input
									id="skill-ref"
									value={values.ref}
									onChange={(event) =>
										change({ ...snapshot.current, ref: event.target.value })
									}
								/>
								<p className="field-help">
									A branch, tag or commit. Leave empty to find the source’s
									current default version.
								</p>
							</div>
						</fieldset>
					) : values.action === "install" ? (
						<section className="form-section">
							<h3>Found skills</h3>
							<p>
								{values.source}
								{values.ref ? ` · ${values.ref}` : ""}
							</p>
							<SkillRows
								key={discovery?.id}
								rows={candidates}
								source={discovery?.source || ""}
								gitRef={discovery?.ref || ""}
								view={candidatePage}
								setView={setCandidatePage}
								selection={{
									selected: values.selected,
									busy,
									change: (selected) =>
										change({ ...snapshot.current, selected }),
								}}
							/>
							{!candidates.some((row) => !row.error) ? (
								<p>
									No valid skills were found. Keep this draft and find a
									corrected source.
								</p>
							) : null}
						</section>
					) : (
						<section className="form-section">
							<h3>{values.name}</h3>
							<p>
								Review this exact Library entry before removing it. Existing
								sandbox copies are kept.
							</p>
						</section>
					)}
					{browsing ? (
						<DirectoryPicker
							initial={values.source.includes("://") ? "" : values.source}
							onCancel={() => setBrowsing(false)}
							onSelect={(source) => {
								change({ ...snapshot.current, source });
								setBrowsing(false);
							}}
						/>
					) : null}
					<footer className="draft-footer lifecycle-actions" ref={footer}>
						<span>
							{saving
								? "Saving…"
								: identity.revision
									? "Draft saved on this computer"
									: "Changes save as you type."}
						</span>
						{review ? (
							<button
								type="button"
								disabled={busy || unconfirmed}
								onClick={() => setReview(null)}
							>
								Back to editing
							</button>
						) : (
							<button
								type="button"
								disabled={busy}
								onClick={() => setDiscard(true)}
							>
								Discard this draft…
							</button>
						)}
						<button
							type="button"
							className="primary"
							disabled={
								busy ||
								(!review &&
									values.action === "install" &&
									!values.selected.length) ||
								Boolean(
									review?.confirmation && confirmation !== review.confirmation,
								)
							}
							onClick={() => void primary()}
						>
							{busy
								? "Submitting…"
								: unconfirmed
									? "Retry exact submission"
									: review || values.action === "discover"
										? label
										: "Review skill changes"}
						</button>
						{unconfirmed ? (
							<button type="button" onClick={onJobs}>
								Check Jobs
							</button>
						) : null}
					</footer>
					{discard ? (
						<DiscardDialog
							name={values.name || "this skill selection"}
							kind="library"
							busy={busy}
							error={error}
							onCancel={() => setDiscard(false)}
							onDiscard={() => void discardDraft()}
						/>
					) : null}
				</>
			) : (
				<>
					<div className="library-toolbar">
						<h2>Skills</h2>
						<button
							type="button"
							disabled={loading || busy}
							onClick={() => void refresh()}
						>
							<RefreshCw size={18} /> Refresh Skills
						</button>
						<button
							type="button"
							className="primary"
							disabled={busy}
							onClick={() => void open(initial())}
						>
							<Plus size={18} /> Add skills…
						</button>
					</div>
					<p className="quiet">
						Install skills in Library, then select them in each sandbox’s Skills
						settings.
					</p>
					{loading ? (
						<p role="status">
							<LoaderCircle className="spin" size={18} /> Reading Skills
							Library…
						</p>
					) : null}
					{data?.drafts.length ? (
						<details className="form-section">
							<summary>Saved skill drafts</summary>
							<CollectionTable
								label="Skill drafts"
								columnLabels={{
									name: "Draft",
									description: "Reference",
									version: "Revision",
								}}
								searchHint="Draft name or reference…"
								rows={data.drafts.map((draft) => ({
									id: draft.id,
									name: draft.label,
									description: draft.id.slice(0, 12),
									version: `r${draft.revision}`,
									details: [
										["Draft reference", draft.id],
										["Revision", String(draft.revision)],
									],
									actions: (
										<button
											type="button"
											aria-label={draft.label}
											disabled={busy}
											onClick={() => void recover(draft.id)}
										>
											Resume
										</button>
									),
								}))}
							/>
						</details>
					) : null}
					{data?.discoveries.length ? (
						<details className="form-section">
							<summary>Found sources</summary>
							<CollectionTable
								label="Found sources"
								columnLabels={{
									name: "Source",
									description: "Git ref",
									version: "Found",
								}}
								searchHint="Source, ref or date…"
								rows={data.discoveries.map((row) => ({
									id: row.id,
									name: row.source,
									description: row.ref || "Default",
									version: new Date(row.created * 1000).toLocaleString(),
									details: [
										["Source", row.source],
										["Git ref", row.ref || "Default"],
										["Found", new Date(row.created * 1000).toLocaleString()],
									],
									actions: (
										<button
											type="button"
											disabled={busy}
											onClick={() => void openDiscovery(row.id)}
										>
											View found skills
										</button>
									),
								}))}
							/>
						</details>
					) : null}
					<CollectionTable
						emptyMessage="No skills installed in Library. Add a trusted source to choose its skills."
						label="Skills"
						rows={(data?.skills || []).map((row) => ({
							id: row.id,
							error: row.error,
							name: row.name,
							description: row.description,
							version: version(row),
							attributes: { "data-skill-id": row.id },
							details: [
								["Source", row.source || "Source hidden"],
								["Folder", row.folder],
								["Git ref", row.ref || ""],
								["Revision", row.commit],
								["Snapshot", row.context_digest || row.digest || ""],
								["Status", row.error || "Ready"],
							],
							actions: (
								<>
									{row.source ? (
										<button
											type="button"
											disabled={busy}
											onClick={() =>
												void open({
													...initial(),
													source: row.source || "",
													ref: row.ref || "",
												})
											}
										>
											Find updates…
										</button>
									) : null}
									<button
										type="button"
										disabled={busy}
										onClick={() =>
											void open({
												...initial(),
												action: "remove",
												entry: row.id,
												name: row.name,
											})
										}
									>
										Remove…
									</button>
								</>
							),
						}))}
					/>
				</>
			)}
		</div>
	);
}
