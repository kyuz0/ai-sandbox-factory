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
import { APIError, api, newID } from "./api";
import { DirectoryPicker } from "./DirectoryPicker";
import { DraftQueue } from "./draftQueue";
import { DiscardDialog } from "./SettingsView";
import type { Draft, Job } from "./types";
import { useFooterSpace } from "./useFooterSpace";

type Kind = "profile" | "provider";
type Values = Record<
	"kind" | "action" | "name" | "source" | "ref" | "subdir",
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
	drafts: { id: string; revision: number; label: string }[];
}
interface Review {
	id: string;
	title: string;
	values: Values;
	notes: string[];
	kept: string[];
	confirmation: string;
	resolved_source: string;
}
const initial = (kind: Kind): Values => ({
	kind,
	action: "add",
	name: "",
	source: "",
	ref: "",
	subdir: ".",
});
const kindLabels = { profile: "Profiles", provider: "Provider plugins" };
const actionLabels: Record<string, string> = {
	add: "Install package",
	update: "Fetch update",
	remove: "Unregister package",
};

export function LibraryView({
	guard,
	onJob,
	onJobs,
}: {
	guard: RefObject<(() => Promise<void>) | null>;
	onJob: (job: Job) => void;
	onJobs: () => void;
}) {
	const [data, setData] = useState<Metadata | null>(null);
	const [kind, setKind] = useState<Kind>("profile");
	const [area, setArea] = useState("packages");
	const [editing, setEditing] = useState(false);
	const [values, setValues] = useState(initial("profile"));
	const snapshot = useRef(values);
	const [identity, setIdentity] = useState({ id: newID(), revision: 0 });
	const [saving, setSaving] = useState(false);
	const [saveError, setSaveError] = useState("");
	const [error, setError] = useState("");
	const [busy, setBusy] = useState(false);
	const [loading, setLoading] = useState(false);
	const [review, setReview] = useState<Review | null>(null);
	const [confirmation, setConfirmation] = useState("");
	const [unconfirmed, setUnconfirmed] = useState(false);
	const admission = useRef(false);
	const invocation = useRef(newID());
	const live = useRef(true);
	const request = useRef(0);
	const [browsing, setBrowsing] = useState(false);
	const [discard, setDiscard] = useState(false);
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
		const owner = ++request.current;
		setLoading(true);
		try {
			const next = await api<Metadata>("/api/library");
			if (live.current && owner === request.current) {
				setData(next);
				setError("");
			}
		} catch (reason) {
			if (live.current && owner === request.current) setError(String(reason));
		} finally {
			if (live.current && owner === request.current) setLoading(false);
		}
	}, []);
	useEffect(() => {
		live.current = true;
		void refresh();
		function protect(event: BeforeUnloadEvent) {
			if (writer.pending || writer.failure || admission.current) {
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
			snapshot.current = next;
			setValues(next);
			setEditing(true);
			setReview(null);
			setConfirmation("");
			setUnconfirmed(false);
			admission.current = false;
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
				await refresh();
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
		setUnconfirmed(true);
		admission.current = true;
		try {
			const job = await api<Job>("/api/library/apply", {
				review: review.id,
				invocation: invocation.current,
				confirmation,
			});
			if (live.current) {
				admission.current = false;
				onJob(job);
			}
		} catch (reason) {
			if (live.current) {
				const refused =
					reason instanceof APIError && reason.admission === "not-admitted";
				if (refused) {
					admission.current = false;
					setUnconfirmed(false);
				}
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
	return (
		<div className="library-page">
			{error ? (
				<p className="error" role="alert">
					{error}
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
					<h2>{review?.title || actionLabels[values.action]}</h2>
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
											["Package name", review.values.name],
											["Package type", review.values.kind],
											...(review.resolved_source
												? [["Resolved source folder", review.resolved_source]]
												: []),
											...(review.values.action !== "remove"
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
									<label htmlFor="library-confirmation">
										Type {review.confirmation} to unregister this package
									</label>
									<input
										id="library-confirmation"
										value={confirmation}
										disabled={busy || unconfirmed}
										onChange={(event) => setConfirmation(event.target.value)}
									/>
								</div>
							) : null}
						</>
					) : (
						<fieldset disabled={busy} className="creation-fields">
							<section className="form-section">
								<h3>Package source</h3>
								{values.action === "add" ? (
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
											: actionLabels[values.action]}
								</button>
							</>
						) : (
							<>
								<button
									type="button"
									disabled={busy}
									onClick={() => setDiscard(true)}
								>
									Discard this draft…
								</button>
								<button
									type="button"
									className="primary"
									disabled={busy}
									onClick={() => void preview()}
								>
									{busy ? "Reviewing…" : "Review package action"}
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
							error={error}
							onCancel={() => setDiscard(false)}
							onDiscard={() => void discardDraft()}
						/>
					) : null}
				</div>
			) : (
				<>
					<nav className="library-tabs" aria-label="Library areas">
						{Object.entries(kindLabels).map(([key, label]) => (
							<button
								key={key}
								type="button"
								className={
									area === "packages" && kind === key ? "selected" : ""
								}
								aria-pressed={area === "packages" && kind === key}
								onClick={() => {
									setKind(key as Kind);
									setArea("packages");
								}}
							>
								{label}
							</button>
						))}
						{["Skills", "AWS access", "System prompt add-ons"].map((label) => (
							<button
								key={label}
								type="button"
								aria-pressed={area === label}
								className={area === label ? "selected" : ""}
								onClick={() => setArea(label)}
							>
								{label}
							</button>
						))}
					</nav>
					{area === "packages" ? (
						<>
							<div className="library-toolbar">
								<h2>{kindLabels[kind]}</h2>
								<button
									type="button"
									disabled={busy || loading}
									onClick={() => void refresh()}
								>
									<RefreshCw size={18} /> Refresh Library
								</button>
								<button
									type="button"
									className="primary"
									disabled={busy || !data}
									onClick={() => void open(initial(kind))}
								>
									<Plus size={18} /> Install {kind}…
								</button>
							</div>
							<p className="quiet">
								Library updates prepare packages for new sandboxes and explicit
								source updates. They keep running sandboxes and their applied
								snapshots.
							</p>
							{loading ? (
								<p role="status">
									<LoaderCircle size={18} className="spin" /> Reading Library…
								</p>
							) : null}
							{data?.drafts.length ? (
								<details className="form-section">
									<summary>Saved Library drafts</summary>
									{data.drafts.map((draft) => (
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
							<div className="library-packages">
								{data?.packages
									.filter((item) => item.kind === kind)
									.map((item) => (
										<section className="library-package" key={item.name}>
											<div>
												<h3>{item.name}</h3>
												<p>{item.description}</p>
											</div>
											<p className="quiet">
												{item.builtin
													? "Built in · updated with Factory"
													: item.commit
														? `Git commit ${item.commit.slice(0, 12)}`
														: "Installed from a local folder"}
											</p>
											{item.error ? (
												<p className="error">{item.error}</p>
											) : null}
											<div className="group-actions">
												{item.values ? (
													<button
														type="button"
														disabled={busy}
														aria-label={`Fetch update for ${item.name}`}
														onClick={() => void open(item.values as Values)}
													>
														Fetch update…
													</button>
												) : null}
												{item.remove_values ? (
													<button
														type="button"
														disabled={busy}
														aria-label={`Unregister ${item.name}`}
														onClick={() =>
															void open(item.remove_values as Values)
														}
													>
														Unregister…
													</button>
												) : null}
											</div>
										</section>
									))}
							</div>
							{data && !data.packages.some((item) => item.kind === kind) ? (
								<p>
									No packages in this area. Install a trusted package to add
									one.
								</p>
							) : null}
						</>
					) : (
						<section className="form-section">
							<h2>{area}</h2>
							<p>
								Manage {area.toLowerCase()} in the terminal Library. Existing
								entries are kept.
							</p>
						</section>
					)}
				</>
			)}
		</div>
	);
}
