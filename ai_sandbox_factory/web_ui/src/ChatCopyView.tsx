import { ArrowLeft, ChevronDown, LoaderCircle } from "lucide-react";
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
import { DraftQueue } from "./draftQueue";
import type { Draft, Job } from "./types";
import { useFooterSpace } from "./useFooterSpace";
import "./TransfersView.css";

interface Source {
	id: string;
	name: string;
	instance: string;
	created: number;
	rows: { path: string; title: string; cwd: string; error: string }[];
}
interface Selection {
	snapshot: string;
	path: string;
	target: string;
	target_instance: string;
}
interface Metadata {
	name: string;
	instance: string;
	sources: Source[];
	pending_sources: { id: string; created: number }[];
	targets: { name: string; instance: string; agent: string; status: string }[];
	drafts: Draft[];
}
interface Review {
	id: string;
	name: string;
	instance: string;
	title: string;
	chat: string;
	path: string;
	different_workspace: boolean;
	messages: number;
	dropped: { kind: string; count: number; label: string }[];
	warnings: string[];
}

export function ChatCopyView({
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
	const base = `/api/sandboxes/${encodeURIComponent(name)}/chat-copy`;
	const live = useRef(true),
		busy = useRef(false),
		captureID = useRef(newID());
	const alert = useRef<HTMLDivElement>(null);
	const [data, setData] = useState<Metadata | null>(null),
		[values, setValues] = useState<Selection | null>(null),
		[review, setReview] = useState<Review | null>(null);
	const [recoveryError, setRecoveryError] = useState("");
	const [working, setWorking] = useState(false),
		[error, setError] = useState(""),
		[saveError, setSaveError] = useState(""),
		[saving, setSaving] = useState(false),
		[pending, setPending] = useState<ServiceSubmission | null>(null);
	const uncertain = useRef<ServiceSubmission | null>(null),
		footer = useFooterSpace(true, true);
	const queue = useRef<DraftQueue<Selection> | null>(null);
	if (!queue.current)
		queue.current = new DraftQueue<Selection>(
			{ id: newID(), revision: 0 },
			async (identity, selected) => {
				const saved = await api<Draft>(`${base}/draft`, {
					...identity,
					instance,
					values: selected,
				});
				if (live.current)
					setData(
						(old) =>
							old && {
								...old,
								drafts: [
									saved,
									...old.drafts.filter((row) => row.id !== saved.id),
								],
							},
					);
				return saved;
			},
			(status) => {
				if (live.current) {
					setSaving(status.saving);
					setSaveError(status.error);
				}
			},
		);
	const writer = queue.current;
	guard.current = () => writer.flush();
	useEffect(() => {
		if (error) alert.current?.scrollIntoView({ block: "center" });
	}, [error]);
	const load = useCallback(async () => {
		const next = await api<Metadata>(`${base}/metadata`, { instance });
		if (!live.current) return;
		if (next.name !== name || next.instance !== instance)
			throw new Error(
				"The source sandbox was replaced. Open its current chat copy form.",
			);
		setData(next);
	}, [base, instance, name]);
	const run = useCallback(async (task: () => Promise<void>) => {
		if (busy.current) return;
		busy.current = true;
		setWorking(true);
		setError("");
		try {
			await task();
		} catch (reason) {
			if (live.current) setError(String(reason));
		} finally {
			busy.current = false;
			if (live.current) setWorking(false);
		}
	}, []);
	useEffect(() => {
		live.current = true;
		try {
			uncertain.current = readSandboxSubmission(name, instance, "chat-copy");
			setPending(uncertain.current);
		} catch (reason) {
			setRecoveryError(String(reason));
		}
		void run(load);
		const protect = (event: BeforeUnloadEvent) => {
			if (writer.pending || writer.failure || uncertain.current) {
				event.preventDefault();
				event.returnValue = "";
			}
		};
		window.addEventListener("beforeunload", protect);
		return () => {
			live.current = false;
			window.removeEventListener("beforeunload", protect);
		};
	}, [name, instance, writer, run, load]);
	function edit(next: Selection) {
		setValues(next);
		setReview(null);
		writer.queue(next);
	}
	async function selectSnapshot(source: Source) {
		await writer.flush();
		if (!live.current) return;
		writer.adopt({ id: newID(), revision: 0 });
		edit({ snapshot: source.id, path: "", target: "", target_instance: "" });
	}
	async function capture(id = captureID.current) {
		await writer.flush();
		if (!live.current) return;
		const source = await api<Source>(`${base}/capture`, {
			instance,
			id,
		});
		if (!live.current) return;
		if (
			source.id !== id ||
			source.name !== name ||
			source.instance !== instance
		)
			throw new Error(
				"Factory returned a different chat snapshot. Reload the retained snapshots before choosing one.",
			);
		captureID.current = newID();
		setData(
			(old) =>
				old && {
					...old,
					pending_sources: old.pending_sources.filter(
						(row) => row.id !== source.id,
					),
					sources: [
						source,
						...old.sources.filter((row) => row.id !== source.id),
					],
				},
		);
		await selectSnapshot(source);
	}
	async function resume(draft: Draft) {
		await writer.flush();
		const current = await api<Draft>(`/api/drafts/${draft.id}`);
		if (!live.current) return;
		if (current.name !== `@chat-copy:${name}` || current.instance !== instance)
			throw new Error("This selection belongs to another source instance.");
		writer.adopt({ id: current.id, revision: current.revision });
		setValues(current.sections[0].values as unknown as Selection);
		setReview(null);
	}
	async function preview() {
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
		const selected =
			retry ||
			(review && { name, instance, review: review.id, invocation: newID() });
		if (!selected) return;
		saveSandboxSubmission(selected, "chat-copy");
		uncertain.current = selected;
		setPending(selected);
		try {
			const job = await api<Job>(`${base}/apply`, {
				instance,
				review: selected.review,
				invocation: selected.invocation,
			});
			if (
				job.id !== selected.review ||
				job.invocation !== selected.invocation ||
				job.kind !== "chat-copy"
			)
				throw new Error(
					"Factory did not confirm this exact chat copy. Check the saved submission.",
				);
			clearSandboxSubmission(selected, "chat-copy");
			uncertain.current = null;
			if (live.current) {
				setPending(null);
				setReview(null);
				onJob(job);
			}
		} catch (reason) {
			if (reason instanceof APIError && reason.admission === "not-admitted") {
				clearSandboxSubmission(selected, "chat-copy");
				uncertain.current = null;
				if (live.current) {
					setPending(null);
					setReview(null);
				}
			}
			throw reason;
		}
	}
	const source = data?.sources.find((row) => row.id === values?.snapshot),
		disabled = working || Boolean(pending) || Boolean(recoveryError) || !data;
	return (
		<div className="settings-page transfers-view chat-copy-view">
			<button type="button" className="breadcrumb" onClick={onBack}>
				<ArrowLeft size={16} /> Sandboxes
			</button>
			<h1>{review ? "Review chat copy" : "Continue in another sandbox"}</h1>
			<p>
				Stop both sandboxes first. Copy a selected conversation into a new
				destination chat; existing chats and source files are kept.
			</p>
			{recoveryError && (
				<div role="alert" className="notice">
					{recoveryError}
				</div>
			)}
			{error && (
				<div role="alert" className="notice" ref={alert}>
					{error}
					<button
						type="button"
						disabled={working}
						onClick={() => void run(load)}
					>
						Reload chat copy
					</button>
				</div>
			)}
			{saveError && (
				<div role="alert" className="notice">
					{saveError}
					<button type="button" onClick={() => writer.retry()}>
						Retry saving selection
					</button>
					<button type="button" onClick={() => writer.fork(newID())}>
						Keep as separate selection
					</button>
				</div>
			)}
			{working && (
				<p role="status">
					<LoaderCircle size={16} className="spin" /> Preparing chat copy…
				</p>
			)}
			{pending && (
				<div className="notice">
					<p>Check the saved submission before making another copy.</p>
					<button
						type="button"
						disabled={working}
						onClick={() => void run(() => submit(pending))}
					>
						Check chat copy submission
					</button>
				</div>
			)}
			{review ? (
				<section className="transfer-panel" aria-label="Reviewed chat copy">
					<h2>Selected conversation</h2>
					<p className="chat-copy-title">{review.chat}</p>
					<details className="expand-group">
						<summary>
							<ChevronDown size={18} />
							<span>Conversation details</span>
						</summary>
						<div className="accordion-body">
							<dl className="transfer-facts">
								<div>
									<dt>Title</dt>
									<dd>{review.chat}</dd>
								</div>
								<div>
									<dt>Source path</dt>
									<dd>{review.path}</dd>
								</div>
							</dl>
						</div>
					</details>
					<p>
						{review.messages} messages → {review.name}
					</p>
					<p>
						Conversation text and saved tool output will be shared with the
						destination agent.
					</p>
					{review.different_workspace && (
						<p>
							This destination uses a different project folder. Earlier files
							and edits may be absent.
						</p>
					)}
					{!!review.dropped.length && (
						<>
							<h3>Changed or omitted during conversion</h3>
							<ul>
								{review.dropped.map((row) => (
									<li key={row.kind}>{row.label}</li>
								))}
							</ul>
						</>
					)}
					{[...new Set(review.warnings)].map((warning) => (
						<p key={warning}>{warning}</p>
					))}
				</section>
			) : (
				<>
					<button
						type="button"
						disabled={disabled}
						onClick={() => void run(() => capture())}
					>
						Read saved chats
					</button>
					{error && (
						<button
							type="button"
							disabled={disabled}
							onClick={() => {
								captureID.current = newID();
								void run(() => capture());
							}}
						>
							Read a new snapshot
						</button>
					)}
					{data &&
						(data.sources.length > 0 || data.pending_sources.length > 0) && (
							<details className="transfer-drafts expand-group">
								<summary>
									<ChevronDown size={18} />
									<span>
										Saved snapshots (
										{data.sources.length + data.pending_sources.length})
									</span>
								</summary>
								<div className="accordion-body">
									<CollectionTable
										label="chat snapshots"
										columnLabels={{
											name: "Captured",
											description: "Chats",
											version: "State",
										}}
										rows={[
											...data.sources.map((row) => ({
												id: row.id,
												name: new Date(row.created * 1000).toLocaleString(),
												description: `${row.rows.length} chats`,
												version:
													values?.snapshot === row.id ? "Selected" : "Ready",
												details: [["Snapshot", row.id]] as [string, string][],
												actions: (
													<button
														type="button"
														disabled={disabled}
														onClick={() => void run(() => selectSnapshot(row))}
													>
														Choose
													</button>
												),
											})),
											...data.pending_sources.map((row) => ({
												id: row.id,
												name: new Date(row.created * 1000).toLocaleString(),
												description: "Interrupted capture retained",
												version: "Needs attention",
												error: "Incomplete",
												details: [["Snapshot", row.id]] as [string, string][],
												actions: (
													<button
														type="button"
														disabled={disabled}
														onClick={() => void run(() => capture(row.id))}
													>
														Recover snapshot
													</button>
												),
											})),
										]}
									/>
								</div>
							</details>
						)}

					{source && (
						<CollectionTable
							label="saved chats"
							columnLabels={{
								name: "Chat",
								description: "Starting directory",
								version: "Selection",
							}}
							rows={source.rows.map((row) => ({
								id: row.path,
								name: row.title,
								description: row.cwd,
								version: row.path === values?.path ? "Selected" : "",
								error: row.error,
								details: [
									["Source path", row.path],
									["Starting directory", row.cwd],
									...(row.error
										? [["Status", row.error] as [string, string]]
										: []),
								],
								actions: (
									<button
										type="button"
										disabled={disabled || Boolean(row.error)}
										onClick={() =>
											values && edit({ ...values, path: row.path })
										}
									>
										{row.path === values?.path ? "Selected" : "Select"}
									</button>
								),
							}))}
						/>
					)}
					{values && (
						<label className="transfer-field">
							<span>Destination sandbox</span>
							<select
								disabled={disabled}
								value={values.target}
								onChange={(event) => {
									const target = data?.targets.find(
										(row) => row.name === event.target.value,
									);
									if (!target && !event.target.value)
										edit({ ...values, target: "", target_instance: "" });
									if (target)
										edit({
											...values,
											target: target.name,
											target_instance: target.instance,
										});
								}}
							>
								<option value="">Choose a destination</option>
								{data?.targets.map((row) => (
									<option key={row.instance} value={row.name}>
										{row.name} · {row.agent} · {row.status}
									</option>
								))}
							</select>
						</label>
					)}
					{!!data?.drafts.length && (
						<details className="transfer-drafts expand-group">
							<summary>
								<ChevronDown size={18} />
								<span>Saved chat selections ({data.drafts.length})</span>
							</summary>
							<div className="accordion-body">
								<CollectionTable
									label="chat selections"
									rows={data.drafts.map((row) => ({
										id: row.id,
										name: String(
											row.sections[0]?.values.target ||
												"No destination selected",
										),
										description: String(
											row.sections[0]?.values.path || "No chat selected",
										),
										version: new Date(row.updated * 1000).toLocaleString(),
										details: [
											[
												"Source snapshot",
												String(row.sections[0]?.values.snapshot),
											],
										],
										actions: (
											<button
												type="button"
												disabled={disabled}
												onClick={() => void run(() => resume(row))}
											>
												Resume
											</button>
										),
									}))}
								/>
							</div>
						</details>
					)}
				</>
			)}
			<footer ref={footer} className="draft-footer">
				<div className="draft-summary">
					<span role="status">
						{working ? (
							<>
								<LoaderCircle size={16} className="spin" /> Working…
							</>
						) : saving ? (
							"Saving selection…"
						) : (
							"Selections and source snapshots are kept."
						)}
					</span>
				</div>
				<button
					type="button"
					onClick={() => (review ? setReview(null) : onBack())}
					disabled={disabled}
				>
					Back
				</button>
				{review ? (
					<button
						type="button"
						className="primary"
						disabled={disabled || Boolean(saveError)}
						onClick={() => void run(() => submit())}
					>
						Copy chat
					</button>
				) : (
					<button
						type="button"
						className="primary"
						disabled={
							disabled || !values?.path || !values.target || Boolean(saveError)
						}
						onClick={() => void run(preview)}
					>
						Preview copy
					</button>
				)}
			</footer>
		</div>
	);
}
