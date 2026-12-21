import {
	ArrowLeft,
	FolderOpen,
	LoaderCircle,
	Plus,
	RefreshCw,
} from "lucide-react";
import {
	type RefObject,
	useCallback,
	useEffect,
	useRef,
	useState,
} from "react";
import { AWSLibraryView } from "./AWSLibraryView";
import { APIError, api, type LibrarySubmission, newID } from "./api";
import { CollectionTable } from "./CollectionTable";
import { DirectoryPicker } from "./DirectoryPicker";
import { DraftQueue } from "./draftQueue";
import { LibraryUpdates } from "./LibraryUpdates";
import { DiscardDialog } from "./SettingsView";
import { SkillsLibraryView } from "./SkillsLibraryView";
import { Tabs } from "./Tabs";
import type { Draft, Inventory, Job } from "./types";
import { useActionError } from "./useActionError";
import { useFooterSpace } from "./useFooterSpace";

type Kind = "profile" | "provider" | "prompt";
type Values = Record<
	"kind" | "action" | "name" | "source" | "ref" | "subdir" | "key" | "text",
	string
>;
interface Package {
	kind: Kind;
	name: string;
	description: string;
	builtin: boolean;
	commit?: string;
	error?: string;
	values?: Values;
	remove_values?: Values;
}
interface Metadata {
	packages: Package[];
	drafts: { id: string; revision: number; label: string; kind: Kind }[];
}
interface Review {
	id: string;
	title: string;
	values: Values;
	notes: string[];
	kept: string[];
	confirmation: string;
	resolved_source: string;
	registry_dir: string;
	before: { name: string; text: string } | null;
}
const initial = (kind: Kind): Values => ({
	kind,
	action: "add",
	name: "",
	source: "",
	ref: "",
	subdir: ".",
	key: "",
	text: "",
});
const kindLabels = {
	profile: "Profiles",
	provider: "Provider plugins",
	prompt: "System prompt add-ons",
};
const actionLabels: Record<string, string> = {
	add: "Install package",
	update: "Fetch update",
	remove: "Unregister package",
};

export function LibraryView({
	inventory,
	updatesFor,
	refresh: refreshInventory,
	reviewPackage,
	guard,
	onJob,
	onJobs,
	initialSkillDiscovery,
	submitLibrary,
	pendingSubmission,
}: {
	inventory: Inventory | null;
	updatesFor?: string;
	refresh: () => Promise<void>;
	reviewPackage: (name: string, skill: boolean) => void;
	guard: RefObject<(() => Promise<void>) | null>;
	onJob: (job: Job) => void;
	onJobs: () => void;
	initialSkillDiscovery?: string;
	pendingSubmission: LibrarySubmission | null;
	submitLibrary: (
		body: LibrarySubmission["body"],
		title: string,
	) => Promise<Job>;
}) {
	const [data, setData] = useState<Metadata | null>(null);
	const [kind, setKind] = useState<Kind>("profile");
	const [area, setArea] = useState(
		updatesFor ? "updates" : initialSkillDiscovery ? "Skills" : "packages",
	);
	const areaRequest = useRef(0);
	const [skillDiscovery, setSkillDiscovery] = useState(initialSkillDiscovery);
	const [editing, setEditing] = useState(false);
	const [values, setValues] = useState(initial("profile"));
	const snapshot = useRef(values);
	const [identity, setIdentity] = useState({ id: newID(), revision: 0 });
	const [saving, setSaving] = useState(false);
	const [saveError, setSaveError] = useState("");
	const [error, setError, errorRef] = useActionError<HTMLParagraphElement>();
	const [readError, setReadError] = useState("");
	const [busy, setBusy] = useState(false);
	const [loading, setLoading] = useState(false);
	const [review, setReview] = useState<Review | null>(null);
	const [confirmation, setConfirmation] = useState("");
	const invocation = useRef(newID());
	const unconfirmed = pendingSubmission?.body.invocation === invocation.current;
	const live = useRef(true);
	const request = useRef(0);
	const [browsing, setBrowsing] = useState(false);
	const [discard, setDiscard] = useState(false);
	const [discardError, setDiscardError] = useState("");
	const footer = useFooterSpace(editing);
	const prompt = values.kind === "prompt";
	const areaDrafts = data?.drafts.filter((draft) => draft.kind === kind) || [];
	const actionLabel = prompt
		? values.action === "remove"
			? "Remove add-on"
			: "Save add-on"
		: actionLabels[values.action];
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
	if (area !== "Skills" && area !== "AWS access") guard.current = flush;
	const refresh = useCallback(
		async (manual = false) => {
			const owner = ++request.current;
			setLoading(true);
			try {
				const next = await api<Metadata>("/api/library");
				if (live.current && owner === request.current) {
					setData(next);
					setReadError("");
					if (manual) setError("");
				}
			} catch (reason) {
				if (live.current && owner === request.current)
					(manual ? setError : setReadError)(String(reason));
			} finally {
				if (live.current && owner === request.current) setLoading(false);
			}
		},
		[setError],
	);
	useEffect(() => {
		live.current = true;
		void refresh();
		function protect(event: BeforeUnloadEvent) {
			if (writer.pending || writer.failure) {
				event.preventDefault();
				event.returnValue = "";
			}
		}
		window.addEventListener("beforeunload", protect);
		return () => {
			live.current = false;
			request.current += 1;
			if (guard.current === flush) guard.current = null;
			window.removeEventListener("beforeunload", protect);
		};
	}, [writer, refresh, guard, flush]);
	function change(key: keyof Values, value: string) {
		const next = { ...snapshot.current, [key]: value };
		snapshot.current = next;
		setValues(next);
		writer.queue([{ section: "library", values: next }]);
	}
	async function chooseArea(next: string, selectedKind?: Kind) {
		const owner = ++areaRequest.current;
		try {
			if (guard.current) await guard.current();
			if (!live.current || owner !== areaRequest.current) return;
			if (selectedKind) setKind(selectedKind);
			if (next !== "Skills") setSkillDiscovery(undefined);
			setArea(next);
		} catch (reason) {
			if (live.current && owner === areaRequest.current)
				setError(String(reason));
		}
	}
	async function open(next: Values, draft?: Draft) {
		setBusy(true);
		setError("");
		try {
			await writer.flush();
			if (!live.current) return;
			writer.adopt(
				draft
					? { id: draft.id, revision: draft.revision }
					: { id: newID(), revision: 0 },
			);
			next = { ...initial(next.kind as Kind), ...next };
			snapshot.current = next;
			setValues(next);
			setKind(next.kind as Kind);
			setEditing(true);
			setReview(null);
			setConfirmation("");
			invocation.current = newID();
		} catch (reason) {
			if (live.current) setError(String(reason));
		} finally {
			if (live.current) setBusy(false);
		}
	}
	async function recover(id: string) {
		setBusy(true);
		setError("");
		try {
			await writer.flush();
			const draft = await api<Draft & { name: string }>(`/api/drafts/${id}`);
			if (!live.current) return;
			if (
				draft.name !== "@library" ||
				draft.sections.length !== 1 ||
				draft.sections[0].section !== "library"
			)
				throw new Error(
					"This saved item is not a Library draft. Its contents are kept; choose a listed Library draft.",
				);
			await open(draft.sections[0].values as Values, draft);
		} catch (reason) {
			if (live.current) setError(String(reason));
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
				setError("");
				await refresh(true);
			}
		} catch (reason) {
			if (live.current) setError(String(reason));
		} finally {
			if (live.current) setBusy(false);
		}
	}
	async function preview() {
		setBusy(true);
		setError("");
		try {
			if (!writer.identity.revision)
				writer.queue([{ section: "library", values: snapshot.current }]);
			await writer.flush();
			const next = await api<Review>("/api/library/review", {
				draft: writer.identity.id,
				revision: writer.identity.revision,
			});
			if (live.current) {
				setReview(next);
				invocation.current = newID();
				setConfirmation("");
			}
		} catch (reason) {
			if (live.current) setError(String(reason));
		} finally {
			if (live.current) setBusy(false);
		}
	}
	async function apply() {
		if (!review || busy) return;
		setBusy(true);
		setError("");
		const owner = areaRequest.current;
		try {
			const job = await submitLibrary(
				{
					review: review.id,
					invocation: invocation.current,
					confirmation,
				},
				review.title,
			);
			if (live.current && owner === areaRequest.current) {
				onJob(job);
			}
		} catch (reason) {
			if (live.current) {
				const refused =
					reason instanceof APIError && reason.admission === "not-admitted";
				setError(
					`${reason instanceof Error ? reason.message : String(reason)}${refused ? "" : " Check Jobs or retry this exact submission before reviewing another operation."}`,
				);
			}
		} finally {
			if (live.current) setBusy(false);
		}
	}
	async function discardDraft() {
		setBusy(true);
		setError("");
		setDiscardError("");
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
			if (live.current) setDiscardError(String(reason));
		} finally {
			if (live.current) setBusy(false);
		}
	}
	return (
		<div className="library-page">
			{error ? (
				<p
					className="error action-error"
					role="alert"
					tabIndex={-1}
					ref={discard || browsing ? undefined : errorRef}
				>
					{error}
				</p>
			) : null}
			{readError && !error ? (
				<p className="error" role="alert">
					{readError}
				</p>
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
				<div className="settings-page creation-detail library-detail">
					<button
						type="button"
						className="breadcrumb"
						disabled={busy || unconfirmed}
						onClick={() => void back()}
					>
						<ArrowLeft size={20} /> Library
					</button>
					<h2>{review?.title || actionLabel}</h2>
					<p className="subtitle">
						{kindLabels[values.kind as Kind]}
						{values.name ? ` · ${values.name}` : ""}
					</p>
					{review ? (
						<>
							<section className="form-section">
								<h3>Requested action</h3>
								<dl className="creation-summary">
									{(
										[
											[
												prompt ? "Add-on name" : "Package name",
												review.values.name,
											],
											[
												prompt ? "Library folder" : "Package type",
												prompt ? review.registry_dir : review.values.kind,
											],
											...(review.resolved_source
												? [["Resolved source folder", review.resolved_source]]
												: []),
											...(!prompt && review.values.action !== "remove"
												? [
														["Source", review.values.source],
														[
															"Saved Git ref",
															review.values.ref || "No saved ref",
														],
														["Package subdirectory", review.values.subdir],
													]
												: []),
										] as [string, string][]
									).map(([label, value]) => (
										<div key={label}>
											<dt>{label}</dt>
											<dd>{value}</dd>
										</div>
									))}
								</dl>
								{prompt && review.before ? (
									<>
										<h4>Current instructions · {review.before.name}</h4>
										<pre className="worker-diagnostic">
											{review.before.text}
										</pre>
									</>
								) : null}
								{prompt && values.action !== "remove" ? (
									<>
										<h4>Proposed instructions</h4>
										<pre className="worker-diagnostic">
											{review.values.text}
										</pre>
									</>
								) : null}
							</section>
							<section className="form-section">
								<h3>What will happen</h3>
								{review.notes.map((line) => (
									<p key={line}>{line}</p>
								))}
							</section>
							<section className="form-section">
								<h3>What is kept</h3>
								{review.kept.map((line) => (
									<p key={line}>{line}</p>
								))}
							</section>
							{review.confirmation ? (
								<div className="form-section">
									<div className="field">
										<label htmlFor="library-confirmation">
											Type {review.confirmation} to{" "}
											{prompt
												? "remove this add-on"
												: "unregister this package"}
										</label>
										<input
											id="library-confirmation"
											value={confirmation}
											disabled={busy || unconfirmed}
											onChange={(event) => setConfirmation(event.target.value)}
										/>
									</div>
								</div>
							) : null}
						</>
					) : (
						<fieldset disabled={busy} className="creation-fields">
							<section className="form-section">
								<h3>
									{prompt
										? "Add-on instructions"
										: values.action === "remove"
											? `Unregister ${values.name}`
											: "Package source"}
								</h3>
								{prompt && values.action === "remove" ? (
									<>
										<h4>{values.name}</h4>
										<pre className="worker-diagnostic">{values.text}</pre>
										<p>
											Review the saved instructions before confirming removal.
											Existing sandbox copies are kept.
										</p>
									</>
								) : prompt ? (
									<>
										<div className="field">
											<label htmlFor="prompt-name">Add-on name</label>
											<input
												id="prompt-name"
												value={values.name}
												onChange={(event) => change("name", event.target.value)}
											/>
										</div>
										<div className="field">
											<label htmlFor="prompt-text">Instructions</label>
											<textarea
												id="prompt-text"
												rows={12}
												value={values.text}
												onChange={(event) => change("text", event.target.value)}
											/>
											<p className="field-help">
												Saved privately in Library. Existing sandbox copies keep
												their own instructions.
											</p>
										</div>
									</>
								) : values.action === "add" ? (
									<>
										<div className="field">
											<label htmlFor="library-name">Library name</label>
											<input
												id="library-name"
												value={values.name}
												onChange={(event) => change("name", event.target.value)}
											/>
											<p className="field-help">
												A lowercase name for this installation. It can differ
												from the package’s own name.
											</p>
										</div>
										<div className="field">
											<label htmlFor="library-source">
												Git URL or local folder
											</label>
											<input
												id="library-source"
												value={values.source}
												onChange={(event) =>
													change("source", event.target.value)
												}
											/>
											<button
												type="button"
												className="text-button"
												onClick={() => setBrowsing(true)}
											>
												<FolderOpen size={18} /> Browse source folder…
											</button>
											<p className="field-help">
												Use host Git authentication. Do not put a token or
												password in this field.
											</p>
										</div>
										<div className="field">
											<label htmlFor="library-ref">Git ref (optional)</label>
											<input
												id="library-ref"
												value={values.ref}
												onChange={(event) => change("ref", event.target.value)}
											/>
											<p className="field-help">
												A branch, tag or commit. Leave empty for the current
												default branch when you apply.
											</p>
										</div>
										<div className="field">
											<label htmlFor="library-subdir">
												Package subdirectory
											</label>
											<input
												id="library-subdir"
												value={values.subdir}
												onChange={(event) =>
													change("subdir", event.target.value)
												}
											/>
											<p className="field-help">
												Use . for the repository root, or the package’s relative
												folder.
											</p>
										</div>
									</>
								) : (
									<dl className="creation-summary">
										<div>
											<dt>Package</dt>
											<dd>{values.name}</dd>
										</div>
										{values.action === "update" ? (
											<>
												<div>
													<dt>Registered source</dt>
													<dd>{values.source}</dd>
												</div>
												<div>
													<dt>Saved Git ref</dt>
													<dd>{values.ref || "No saved ref"}</dd>
												</div>
											</>
										) : null}
									</dl>
								)}
							</section>
						</fieldset>
					)}
					{browsing ? (
						<DirectoryPicker
							initial={values.source.includes("://") ? "" : values.source}
							onCancel={() => setBrowsing(false)}
							onSelect={(source) => {
								change("source", source);
								setBrowsing(false);
							}}
						/>
					) : null}
					<footer className="draft-footer lifecycle-actions" ref={footer}>
						<div className="draft-summary">
							<span>
								{saving
									? "Saving…"
									: identity.revision
										? "Draft saved on this computer"
										: prompt
											? "Write the instructions to begin."
											: "Choose the package source to begin."}
							</span>
						</div>
						{review ? (
							<>
								<button
									type="button"
									disabled={busy || unconfirmed}
									onClick={() => setReview(null)}
								>
									Back to editing
								</button>
								<button
									type="button"
									className="primary"
									disabled={
										busy ||
										Boolean(
											review.confirmation &&
												confirmation !== review.confirmation,
										)
									}
									onClick={() => void apply()}
								>
									{busy
										? "Submitting…"
										: unconfirmed
											? "Retry exact submission"
											: actionLabel}
								</button>
							</>
						) : (
							<>
								<button
									type="button"
									disabled={busy}
									onClick={() => {
										setDiscardError("");
										setDiscard(true);
									}}
								>
									Discard this draft…
								</button>
								<button
									type="button"
									className="primary"
									disabled={busy}
									onClick={() => void preview()}
								>
									{busy
										? "Reviewing…"
										: prompt
											? "Review add-on changes"
											: "Review package action"}
								</button>
							</>
						)}
						{unconfirmed ? (
							<button type="button" onClick={onJobs}>
								Check Jobs
							</button>
						) : null}
					</footer>
					{discard ? (
						<DiscardDialog
							name={values.name || "this package"}
							kind="library"
							busy={busy}
							error={discardError}
							onCancel={() => setDiscard(false)}
							onDiscard={() => void discardDraft()}
						/>
					) : null}
				</div>
			) : (
				<Tabs
					label="Library areas"
					items={[
						{ id: "profile", label: "Profiles" },
						{ id: "provider", label: "Provider plugins" },
						{ id: "Skills", label: "Skills" },
						{ id: "AWS access", label: "AWS access" },
						{ id: "prompt", label: "System prompt add-ons" },
						{ id: "updates", label: "Updates" },
					]}
					selected={area === "packages" ? kind : area}
					onSelect={(id) => {
						void (["profile", "provider", "prompt"].includes(id)
							? chooseArea("packages", id as Kind)
							: chooseArea(id));
					}}
				>
					{area === "updates" ? (
						<LibraryUpdates
							inventory={inventory}
							sandbox={updatesFor}
							refresh={refreshInventory}
							busy={busy || loading}
							review={reviewPackage}
							fetchSource={(item) => {
								if (item.kind === "skill") {
									void chooseArea("Skills");
									return;
								}
								const entry = data?.packages.find(
									(row) => row.name === item.name && row.kind === item.kind,
								);
								if (entry?.values) void open(entry.values);
								else
									setError(
										"Refresh the Library to review the current registration.",
									);
							}}
						/>
					) : area === "packages" ? (
						<>
							<div className="library-toolbar">
								<h2>{kindLabels[kind]}</h2>
								<button
									type="button"
									disabled={busy || loading}
									onClick={() => void refresh(true)}
								>
									<RefreshCw size={18} /> Refresh Library
								</button>
								<button
									type="button"
									className="primary"
									disabled={busy || !data}
									onClick={() => void open(initial(kind))}
								>
									<Plus size={18} />{" "}
									{kind === "prompt" ? "New add-on…" : `Install ${kind}…`}
								</button>
							</div>
							<p className="quiet">
								{kind === "prompt"
									? "Save extra instructions to reuse in your sandboxes. Editing or removing a Library add-on keeps copies already assigned to sandboxes."
									: "Library updates prepare packages for new sandboxes and explicit source updates. They keep running sandboxes and their applied snapshots."}
							</p>
							{loading ? (
								<p role="status">
									<LoaderCircle size={18} className="spin" /> Reading Library…
								</p>
							) : null}
							{areaDrafts.length ? (
								<details className="form-section">
									<summary>Saved Library drafts</summary>
									{areaDrafts.map((draft) => (
										<p key={draft.id}>
											<button
												type="button"
												disabled={busy}
												onClick={() => void recover(draft.id)}
											>
												{draft.label}
											</button>
										</p>
									))}
								</details>
							) : null}
							<CollectionTable
								key={kind}
								emptyMessage={
									kind === "prompt"
										? "No add-ons saved. Create one to reuse its instructions in your sandboxes."
										: "No packages in this area. Install a trusted package to add one."
								}
								label={kindLabels[kind]}
								rows={(data?.packages || [])
									.filter((item) => item.kind === kind)
									.map((item) => ({
										id: item.name,
										error: item.error,
										name: item.name,
										description: item.values?.text || item.description,
										version:
											item.kind === "prompt"
												? "Saved instructions"
												: item.builtin
													? "Built in"
													: item.commit
														? item.commit.slice(0, 12)
														: "Local folder",
										details: [
											[
												"Source",
												item.values?.source ||
													(item.builtin
														? "Built in · updated with Factory"
														: "Saved instructions"),
											],
											["Git ref", item.values?.ref || ""],
											["Package subdirectory", item.values?.subdir || ""],
											["Revision", item.commit || ""],
											["Status", item.error || "Ready"],
										],
										actions: (
											<>
												{item.values ? (
													<button
														type="button"
														disabled={busy}
														aria-label={
															item.kind === "prompt"
																? `Edit add-on ${item.name}`
																: `Fetch update for ${item.name}`
														}
														onClick={() => void open(item.values as Values)}
													>
														{item.kind === "prompt" ? "Edit…" : "Fetch update…"}
													</button>
												) : null}
												{item.remove_values ? (
													<button
														type="button"
														disabled={busy}
														aria-label={
															item.kind === "prompt"
																? `Remove add-on ${item.name}`
																: `Unregister ${item.name}`
														}
														onClick={() =>
															void open(item.remove_values as Values)
														}
													>
														{item.kind === "prompt" ? "Remove…" : "Unregister…"}
													</button>
												) : null}
											</>
										),
									}))}
							/>
						</>
					) : area === "Skills" ? (
						<SkillsLibraryView
							guard={guard}
							submitLibrary={submitLibrary}
							pendingSubmission={pendingSubmission}
							onJob={onJob}
							onJobs={onJobs}
							initialDiscovery={skillDiscovery}
						/>
					) : (
						<AWSLibraryView
							guard={guard}
							submitLibrary={submitLibrary}
							pendingSubmission={pendingSubmission}
							onJob={onJob}
							onJobs={onJobs}
						/>
					)}
				</Tabs>
			)}
		</div>
	);
}
