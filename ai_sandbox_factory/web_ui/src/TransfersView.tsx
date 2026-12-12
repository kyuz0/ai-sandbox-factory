import { ArrowLeft, CircleAlert, LoaderCircle } from "lucide-react";
import {
	type RefObject,
	useCallback,
	useEffect,
	useRef,
	useState,
} from "react";
import {
	APIError,
	api,
	clearSandboxSubmission,
	newID,
	readSandboxSubmission,
	type ServiceSubmission,
	saveSandboxSubmission,
} from "./api";
import { CollectionTable } from "./CollectionTable";
import { DirectoryPicker } from "./DirectoryPicker";
import { type DraftIdentity, DraftQueue } from "./draftQueue";
import { DiscardDialog } from "./SettingsView";
import type { Draft, Job } from "./types";
import { useFooterSpace } from "./useFooterSpace";
import "./TransfersView.css";

const actions = {
	"export-settings": "Export settings",
	"export-chats": "Export chats",
	"import-chats": "Import chats",
} as const;
type Action = keyof typeof actions;
type Selection =
	| {
			action: "export-settings" | "export-chats";
			directory: string;
			filename: string;
	  }
	| { action: "import-chats"; source: string };
interface Metadata {
	name: string;
	instance: string;
	agent: string;
	cwd: string;
	directory: string;
	settings_filename: string;
	chats_filename: string;
	drafts: Draft[];
}
interface Review {
	id: string;
	name: string;
	instance: string;
	action: Action;
	path: string;
	agent: string;
	cwd: string;
	count: number | null;
	notes: string[];
}
function defaults(data: Metadata, action: Action): Selection {
	return action === "import-chats"
		? { action, source: "" }
		: {
				action,
				directory: data.directory,
				filename:
					action === "export-settings"
						? data.settings_filename
						: data.chats_filename,
			};
}
function savedValues(draft: Draft): Selection {
	const section = draft.sections[0];
	const value = section?.values;
	if (section?.section === "transfer" && value) {
		if (value.action === "import-chats" && typeof value.source === "string")
			return { action: value.action, source: value.source };
		if (
			(value.action === "export-settings" || value.action === "export-chats") &&
			typeof value.directory === "string" &&
			typeof value.filename === "string"
		)
			return {
				action: value.action,
				directory: value.directory,
				filename: value.filename,
			};
	}
	throw new Error(
		"The saved transfer draft has an unsupported format. Its host record is kept.",
	);
}

export function TransfersView({
	name,
	instance,
	guard,
	onBack,
	onJob,
}: {
	name: string;
	instance: string;
	guard: RefObject<(() => Promise<void>) | null>;
	onBack: () => void;
	onJob: (job: Job) => void;
}) {
	const base = `/api/sandboxes/${encodeURIComponent(name)}/transfers`;
	const page = useRef<HTMLDivElement>(null);
	const live = useRef(true);
	const owner = useRef(0);
	const active = useRef(false);
	const [data, setData] = useState<Metadata | null>(null);
	const [values, setValues] = useState<Selection | null>(null);
	const [review, setReview] = useState<Review | null>(null);
	const [pending, setPending] = useState<ServiceSubmission | null>(null);
	const unconfirmed = useRef<ServiceSubmission | null>(null);
	const [recoveryError, setRecoveryError] = useState("");
	const [error, setError] = useState("");
	const [loadFailed, setLoadFailed] = useState(false);
	const [saveError, setSaveError] = useState("");
	const [working, setWorking] = useState(false);
	const [saving, setSaving] = useState(false);
	const [picker, setPicker] = useState(false);
	const [discard, setDiscard] = useState(false);
	const [identity, setIdentity] = useState(() => ({
		id: newID(),
		revision: 0,
	}));
	const byAction = useRef(
		new Map<Action, { id: DraftIdentity; values: Selection }>(),
	);
	const footer = useFooterSpace();
	const queue = useRef<DraftQueue<Selection> | null>(null);
	if (!queue.current)
		queue.current = new DraftQueue<Selection>(
			identity,
			async (id, selected) => {
				const saved = await api<Draft>(`${base}/draft`, {
					...id,
					instance,
					values: selected,
				});
				if (live.current)
					setData(
						(previous) =>
							previous && {
								...previous,
								drafts: [
									saved,
									...previous.drafts.filter((row) => row.id !== saved.id),
								],
							},
					);
				return saved;
			},
			(status) => {
				if (!live.current) return;
				setIdentity(status.identity);
				setSaving(status.saving);
				setSaveError(status.error);
			},
		);
	const writer = queue.current;
	guard.current = () => writer.flush();

	const load = useCallback(async () => {
		const request = ++owner.current;
		setWorking(true);
		try {
			const next = await api<Metadata>(`${base}/metadata`, { instance });
			if (!live.current || request !== owner.current) return;
			if (next.name !== name || next.instance !== instance)
				throw new Error(
					"The sandbox was replaced. Open its current transfer form from Sandboxes.",
				);
			setData(next);
			setValues((previous) => previous || defaults(next, "export-settings"));
			setLoadFailed(false);
			setError("");
		} catch (reason) {
			if (live.current && request === owner.current) {
				setLoadFailed(true);
				setError(String(reason));
			}
		} finally {
			if (live.current && request === owner.current) setWorking(false);
		}
	}, [base, instance, name]);
	useEffect(() => {
		live.current = true;
		void load();
		try {
			unconfirmed.current = readSandboxSubmission(name, instance, "transfer");
			setPending(unconfirmed.current);
		} catch (reason) {
			setRecoveryError(String(reason));
		}
		function protect(event: BeforeUnloadEvent) {
			if (writer.pending || writer.failure || unconfirmed.current) {
				event.preventDefault();
				event.returnValue = "";
			}
		}
		let frame = 0;
		function revealFocusedControl() {
			cancelAnimationFrame(frame);
			frame = requestAnimationFrame(() => {
				const focused = document.activeElement;
				const bar = page.current?.querySelector(".draft-footer");
				if (
					!(focused instanceof HTMLElement) ||
					!page.current?.contains(focused) ||
					!bar ||
					bar.contains(focused) ||
					focused.closest("dialog")
				)
					return;
				const field = focused.getBoundingClientRect(),
					footer = bar.getBoundingClientRect();
				if (field.top < footer.bottom && field.bottom > footer.top - 6)
					window.scrollBy(0, field.bottom - footer.top + 8);
			});
		}
		window.addEventListener("resize", revealFocusedControl);
		window.addEventListener("beforeunload", protect);
		return () => {
			live.current = false;
			owner.current++;
			window.removeEventListener("beforeunload", protect);
			window.removeEventListener("resize", revealFocusedControl);
			cancelAnimationFrame(frame);
		};
	}, [name, instance, load, writer]);

	async function run(task: () => Promise<void>) {
		if (active.current) return;
		active.current = true;
		setWorking(true);
		setError("");
		try {
			await task();
		} catch (reason) {
			if (live.current) setError(String(reason));
		} finally {
			active.current = false;
			if (live.current) setWorking(false);
		}
	}

	function edit(next: Selection) {
		setValues(next);
		setReview(null);
		setError("");
		writer.queue(next);
	}
	async function select(action: Action, draft?: Draft) {
		if (!data || !values) return;
		await writer.flush();
		if (!live.current) return;
		byAction.current.set(values.action, { id: { ...writer.identity }, values });
		let choice = byAction.current.get(action);
		if (draft) {
			const current = await api<Draft>(`/api/drafts/${draft.id}`);
			if (!live.current) return;
			if (
				current.name !== `@transfers:${name}` ||
				current.instance !== instance
			)
				throw new Error("This draft belongs to a different sandbox instance.");
			choice = {
				id: { id: current.id, revision: current.revision },
				values: savedValues(current),
			};
		}
		writer.adopt(choice?.id || { id: newID(), revision: 0 });
		setValues(choice?.values || defaults(data, action));
		setReview(null);
	}
	async function inspect() {
		if (!values || pending || recoveryError) return;
		if (!writer.identity.revision && !writer.pending) writer.queue(values);
		await writer.flush();
		if (!live.current) return;
		const result = await api<Review>(`${base}/review`, {
			instance,
			draft: writer.identity.id,
			revision: writer.identity.revision,
		});
		if (live.current) setReview(result);
	}
	async function submit(retry?: ServiceSubmission) {
		let selected = retry;
		if (!selected) {
			if (!review || unconfirmed.current || recoveryError) return;
			selected = { name, instance, review: review.id, invocation: newID() };
		}
		saveSandboxSubmission(selected, "transfer");
		unconfirmed.current = selected;
		setPending(selected);
		try {
			const job = await api<Job>(`${base}/apply`, {
				instance,
				review: selected.review,
				invocation: selected.invocation,
			});
			if (
				job.kind !== "transfer" ||
				job.id !== selected.review ||
				job.invocation !== selected.invocation ||
				job.name !== name
			)
				throw new Error(
					"Factory did not confirm this exact transfer. Check the accepted submission.",
				);
			clearSandboxSubmission(selected, "transfer");
			unconfirmed.current = null;
			if (live.current) {
				setPending(null);
				setReview(null);
				onJob(job);
			}
		} catch (reason) {
			if (reason instanceof APIError && reason.admission === "not-admitted") {
				clearSandboxSubmission(selected, "transfer");
				unconfirmed.current = null;
				if (live.current) {
					setPending(null);
					setReview(null);
				}
			}
			throw reason;
		}
	}
	async function remove() {
		if (!values || !data) return;
		if (writer.failure) {
			writer.discardLocal({ id: newID(), revision: 0 });
		} else {
			await writer.flush();
			if (!live.current) return;
			const old = { ...writer.identity };
			if (old.revision)
				await api(`/api/drafts/${old.id}/discard`, { revision: old.revision });
			if (!live.current) return;
			writer.adopt({ id: newID(), revision: 0 });
			setData(
				(previous) =>
					previous && {
						...previous,
						drafts: previous.drafts.filter((row) => row.id !== old.id),
					},
			);
		}
		byAction.current.delete(values.action);
		setValues(defaults(data, values.action));
		setReview(null);
		setDiscard(false);
	}

	const disabled = working || Boolean(pending) || Boolean(recoveryError);
	const selectedPath =
		values?.action === "import-chats" ? values.source : values?.directory;
	const valid =
		values &&
		(values.action === "import-chats"
			? values.source.trim()
			: values.directory.trim() && values.filename.trim());
	return (
		<div className="settings-page transfers-view" ref={page}>
			<button type="button" className="breadcrumb" onClick={onBack}>
				<ArrowLeft size={18} /> Sandboxes
			</button>
			<h1>{review ? "Review transfer" : "Transfer settings and chats"}</h1>
			<p className="subtitle">
				Sandbox {name}
				{data ? ` · ${data.agent}` : ""}
			</p>
			{error && (
				<p className="error" role="alert">
					{error}
				</p>
			)}
			{loadFailed && (
				<button type="button" disabled={working} onClick={() => void load()}>
					Retry loading transfers
				</button>
			)}
			{recoveryError && (
				<p className="error" role="alert">
					{recoveryError}
				</p>
			)}
			{pending && (
				<div className="notice transfer-notice">
					<p>
						<CircleAlert size={16} /> Check the original submission before
						applying another transfer.
					</p>
					<button
						type="button"
						disabled={working}
						onClick={() => void run(() => submit(pending))}
					>
						Check transfer submission
					</button>
				</div>
			)}
			{saveError && (
				<div className="notice transfer-notice">
					<p className="error" role="alert">
						{saveError}
					</p>
					<div className="button-row">
						<button type="button" onClick={() => writer.retry()}>
							Retry draft save
						</button>
						<button type="button" onClick={() => writer.fork(newID())}>
							Save as new draft
						</button>
					</div>
				</div>
			)}
			{!data || !values ? (
				working && (
					<p role="status">
						<LoaderCircle size={16} className="spin" /> Loading transfers…
					</p>
				)
			) : review ? (
				<section className="transfer-panel" aria-label="Reviewed transfer">
					<h2>{actions[review.action]}</h2>
					<dl className="transfer-facts">
						<div>
							<dt>
								{review.action === "import-chats"
									? "Source file"
									: "Destination file"}
							</dt>
							<dd>{review.path}</dd>
						</div>
						{review.action !== "export-settings" && (
							<div>
								<dt>Starting folder</dt>
								<dd>{review.cwd}</dd>
							</div>
						)}
						{review.action === "import-chats" && (
							<div>
								<dt>Backup contents</dt>
								<dd>
									{review.count === null
										? "Native chat history · count unavailable"
										: `${review.count} saved ${review.count === 1 ? "chat" : "chats"}`}
								</dd>
							</div>
						)}
					</dl>
					<ul>
						{review.notes.map((note) => (
							<li key={note}>{note}</li>
						))}
					</ul>
				</section>
			) : (
				<>
					<fieldset className="transfer-panel" disabled={disabled}>
						<label className="transfer-field">
							<span>Action</span>
							<select
								value={values.action}
								onChange={(e) =>
									void run(() => select(e.target.value as Action))
								}
							>
								{Object.entries(actions).map(([key, label]) => (
									<option key={key} value={key}>
										{label}
									</option>
								))}
							</select>
						</label>
						<div className="transfer-fields">
							<div className="transfer-field">
								<label htmlFor="transfer-path">
									{values.action === "import-chats"
										? "Source file"
										: "Destination folder"}
								</label>
								<div className="transfer-path">
									<input
										id="transfer-path"
										value={selectedPath || ""}
										onChange={(event) =>
											edit(
												values.action === "import-chats"
													? { ...values, source: event.target.value }
													: { ...values, directory: event.target.value },
											)
										}
									/>
									<button type="button" onClick={() => setPicker(true)}>
										{values.action === "import-chats"
											? "Browse files…"
											: "Browse folders…"}
									</button>
								</div>
							</div>
							{values.action !== "import-chats" && (
								<label className="transfer-field">
									<span>Backup filename</span>
									<input
										value={values.filename}
										onChange={(e) =>
											edit({ ...values, filename: e.target.value })
										}
									/>
								</label>
							)}
						</div>
					</fieldset>
					{data.drafts.length > 0 && (
						<details className="transfer-drafts">
							<summary>Saved drafts ({data.drafts.length})</summary>
							<button
								type="button"
								disabled={disabled || saving || Boolean(saveError)}
								onClick={() => void load()}
							>
								Refresh drafts
							</button>
							<CollectionTable
								label="transfer drafts"
								columnLabels={{
									name: "Transfer",
									description: "Saved",
									version: "Revision",
								}}
								searchHint="Transfer, filename or folder…"
								rows={data.drafts.map((row) => {
									const saved = savedValues(row);
									return {
										id: row.id,
										name: actions[saved.action],
										description: new Date(row.updated * 1000).toLocaleString(),
										version: `r${row.revision}`,
										details:
											saved.action === "import-chats"
												? [["Source file", saved.source]]
												: [
														["Destination folder", saved.directory],
														["Backup filename", saved.filename],
													],
										actions: (
											<button
												type="button"
												disabled={disabled}
												onClick={() =>
													void run(() => select(saved.action, row))
												}
											>
												Resume
											</button>
										),
									};
								})}
							/>
						</details>
					)}
				</>
			)}
			{data && values && (
				<footer className="draft-footer" ref={footer}>
					<div className="draft-summary">
						<span role="status">
							{working ? (
								<>
									<LoaderCircle size={16} className="spin" /> Working…
								</>
							) : saving ? (
								"Saving draft…"
							) : saveError ? (
								"Draft save needs attention"
							) : identity.revision ? (
								"Draft saved on this computer"
							) : (
								"Choose a host location"
							)}
						</span>
					</div>
					{review ? (
						<>
							<button
								type="button"
								disabled={disabled}
								onClick={() => setReview(null)}
							>
								Back to editing
							</button>
							<button
								type="button"
								className="primary"
								disabled={disabled}
								onClick={() => void run(() => submit())}
							>
								{actions[review.action]}
							</button>
						</>
					) : (
						<>
							<button
								type="button"
								disabled={
									disabled || saving || (!identity.revision && !saveError)
								}
								onClick={() => setDiscard(true)}
							>
								Discard draft
							</button>
							<button
								type="button"
								className="primary"
								disabled={
									disabled || !valid || Boolean(saveError) || loadFailed
								}
								onClick={() => void run(inspect)}
							>
								Review transfer
							</button>
						</>
					)}
				</footer>
			)}
			{picker && values && data && (
				<DirectoryPicker
					preserveFileSelection
					mode={values.action === "import-chats" ? "file" : "directory"}
					initial={selectedPath || data.directory}
					onCancel={() => setPicker(false)}
					onSelect={(path) => {
						edit(
							values.action === "import-chats"
								? { ...values, source: path }
								: { ...values, directory: path },
						);
						setPicker(false);
					}}
				/>
			)}
			{discard && (
				<DiscardDialog
					kind="transfer"
					name={name}
					busy={working}
					localOnly={Boolean(saveError)}
					error={error}
					onCancel={() => setDiscard(false)}
					onDiscard={() => void run(remove)}
				/>
			)}
		</div>
	);
}
