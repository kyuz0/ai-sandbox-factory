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
import { DirectoryPicker } from "./DirectoryPicker";
import { DraftQueue } from "./draftQueue";
import { DiscardDialog } from "./SettingsView";
import type { Draft, Job } from "./types";
import { useFooterSpace } from "./useFooterSpace";
import "./TransfersView.css";

type Values = {
	action: "service-data-export" | "service-data-restore";
	saved: string;
	volume: string;
	service: string;
	directory: string;
	filename: string;
};
type Entry = {
	id: string;
	service: string;
	time: string;
	reason: string;
	image: string;
	image_id?: string;
	profile_digest: string;
	volumes: Record<string, { volume: string; target: string }>;
	targets: string[];
};
type Metadata = {
	name: string;
	instance: string;
	entries: Entry[];
	directory: string;
	drafts: Draft[];
};
type Review = {
	id: string;
	name: string;
	instance: string;
	action: string;
	summary: string[];
};
const initial = (directory = ""): Values => ({
	action: "service-data-export",
	saved: "",
	volume: "",
	service: "",
	directory,
	filename: "",
});
const reasons: Record<string, string> = {
	removed: "Service removed",
	replaced: "Service replaced",
	restored: "Before restore",
};
function savedAt(value: string) {
	const date = new Date(value);
	return Number.isNaN(date.getTime())
		? value
		: date.toLocaleString(undefined, {
				dateStyle: "medium",
				timeStyle: "short",
			});
}

function draftValues(draft: Draft): Values {
	const part = draft.sections[0];
	const value = part?.values;
	if (
		draft.sections.length !== 1 ||
		part?.section !== "service-data" ||
		!value ||
		!["service-data-export", "service-data-restore"].includes(
			String(value.action),
		) ||
		Object.keys(initial()).some((key) => typeof value[key] !== "string")
	)
		throw new Error(
			"The saved service-data draft has an unsupported format. Its record is kept.",
		);
	return value as Values;
}

export function SavedServiceDataView({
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
	const base = `/api/sandboxes/${encodeURIComponent(name)}`;
	const live = useRef(true),
		owner = useRef(0),
		active = useRef(false);
	const [data, setData] = useState<Metadata | null>(null);
	const [values, setValues] = useState<Values>(() => initial());
	const [review, setReview] = useState<Review | null>(null);
	const [pending, setPending] = useState<ServiceSubmission | null>(null);
	const unconfirmed = useRef<ServiceSubmission | null>(null);
	const [recoveryError, setRecoveryError] = useState("");
	const [error, setError] = useState(""),
		[loadFailed, setLoadFailed] = useState(false);
	const [busy, setBusy] = useState(false),
		[save, setSave] = useState({ saving: false, error: "", revision: 0 });
	const [picker, setPicker] = useState(false),
		[discard, setDiscard] = useState(false);
	const target = useRef<HTMLElement>(null);
	const writerRef = useRef<DraftQueue<Values> | null>(null);
	if (!writerRef.current)
		writerRef.current = new DraftQueue<Values>(
			{ id: newID(), revision: 0 },
			async (identity, next) => {
				const draft = await api<Draft>(`${base}/service-data-draft`, {
					...identity,
					instance,
					values: next,
				});
				if (live.current)
					setData(
						(old) =>
							old && {
								...old,
								drafts: [
									draft,
									...old.drafts.filter((row) => row.id !== draft.id),
								],
							},
					);
				return draft;
			},
			(status) => {
				if (live.current)
					setSave({
						saving: status.saving,
						error: status.error,
						revision: status.identity.revision,
					});
			},
		);
	const writer = writerRef.current,
		footer = useFooterSpace(true, true);
	const load = useCallback(async () => {
		const request = ++owner.current;
		setBusy(true);
		setLoadFailed(false);
		setError("");
		try {
			const result = await api<Metadata>(`${base}/saved-service-data`, {
				instance,
			});
			if (!live.current || request !== owner.current) return;
			if (result.name !== name || result.instance !== instance)
				throw new Error(
					"This service data belongs to another sandbox instance.",
				);
			setData(result);
			setValues((old) =>
				old.directory ? old : { ...old, directory: result.directory },
			);
		} catch (reason) {
			if (live.current && request === owner.current) {
				setError(String(reason));
				setLoadFailed(true);
			}
		} finally {
			if (live.current && request === owner.current) setBusy(false);
		}
	}, [base, instance, name]);
	useEffect(() => {
		live.current = true;
		const flush = () => writer.flush();
		guard.current = flush;
		try {
			unconfirmed.current = readSandboxSubmission(
				name,
				instance,
				"service-data",
			);
			setPending(unconfirmed.current);
		} catch (reason) {
			setRecoveryError(String(reason));
		}
		void load();
		function protect(event: BeforeUnloadEvent) {
			if (writer.pending || writer.failure || unconfirmed.current) {
				event.preventDefault();
				event.returnValue = "";
			}
		}
		window.addEventListener("beforeunload", protect);
		return () => {
			live.current = false;
			owner.current++;
			if (guard.current === flush) guard.current = null;
			window.removeEventListener("beforeunload", protect);
		};
	}, [name, instance, guard, load, writer]);
	async function run(task: () => Promise<void>) {
		if (active.current) return;
		active.current = true;
		setBusy(true);
		setError("");
		try {
			await task();
		} catch (reason) {
			if (live.current) setError(String(reason));
		} finally {
			active.current = false;
			if (live.current) setBusy(false);
		}
	}
	function edit(next: Values) {
		setValues(next);
		setReview(null);
		setError("");
		writer.queue(next);
	}
	const selected = data?.entries.find((row) => row.id === values.saved);
	const locked = busy || !!pending || !!recoveryError;
	function choose(row: Entry) {
		const next = {
			...values,
			saved: row.id,
			volume: Object.keys(row.volumes)[0] || "",
			service: row.targets.includes(row.service)
				? row.service
				: row.targets[0] || "",
			filename:
				values.filename || `${name}-${row.service}-${row.id.slice(0, 12)}.tar`,
		};
		edit(next);
		requestAnimationFrame(() => {
			if (live.current) {
				target.current?.focus();
				target.current?.scrollIntoView({ block: "nearest" });
			}
		});
	}
	async function resume(draft: Draft) {
		await writer.flush();
		const current = await api<Draft>(`/api/drafts/${draft.id}`);
		if (!live.current) return;
		if (
			current.id !== draft.id ||
			current.name !== `@service-data:${name}` ||
			current.instance !== instance
		)
			throw new Error("This draft belongs to another sandbox or instance.");
		const next = draftValues(current);
		writer.adopt({ id: current.id, revision: current.revision });
		setValues(next);
		setReview(null);
	}
	async function inspect() {
		await writer.flush();
		if (!live.current) return;
		const result = await api<Review>(`${base}/lifecycle-review`, {
			instance,
			action: values.action,
			values,
		});
		if (!live.current) return;
		if (
			result.name !== name ||
			result.instance !== instance ||
			result.action !== values.action
		)
			throw new Error(
				"The returned service-data review does not match this selection.",
			);
		setReview(result);
	}
	async function submit() {
		if ((!pending && !review) || recoveryError) return;
		let receipt = pending;
		if (!receipt) {
			if (!review) return;
			receipt = { name, instance, review: review.id, invocation: newID() };
		}
		saveSandboxSubmission(receipt, "service-data");
		unconfirmed.current = receipt;
		setPending(receipt);
		try {
			const job = await api<Job>(`${base}/lifecycle-apply`, {
				instance,
				review: receipt.review,
				invocation: receipt.invocation,
				confirmation: "",
			});
			if (
				job.kind !== "lifecycle" ||
				job.id !== receipt.review ||
				job.invocation !== receipt.invocation ||
				job.name !== name
			)
				throw new Error(
					"Factory did not confirm this exact service-data operation. Check Jobs or retry the same submission.",
				);
			clearSandboxSubmission(receipt, "service-data");
			unconfirmed.current = null;
			if (live.current) {
				setPending(null);
				setReview(null);
				onJob(job);
			}
		} catch (reason) {
			if (reason instanceof APIError && reason.admission === "not-admitted") {
				clearSandboxSubmission(receipt, "service-data");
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
		if (writer.failure) writer.discardLocal({ id: newID(), revision: 0 });
		else {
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
		if (live.current) {
			setValues(initial(data?.directory));
			setReview(null);
			setDiscard(false);
		}
	}
	return (
		<div className="settings-page lifecycle-detail">
			<button type="button" className="breadcrumb" onClick={onBack}>
				<ArrowLeft size={18} />
				Sandboxes
			</button>
			<h1>Saved service data in {name}</h1>
			<p className="quiet">
				Recovery copies kept when a service is replaced, removed or restored.
				Export a volume or restore a copy into a compatible service.
			</p>
			{error && (
				<p role="alert" className="error">
					{error}
				</p>
			)}
			{recoveryError && (
				<p role="alert" className="error">
					{recoveryError}
				</p>
			)}
			{busy && !data && (
				<p role="status">
					<LoaderCircle className="spin" size={18} aria-hidden="true" />
					Reading saved service data…
				</p>
			)}
			{loadFailed && (
				<button type="button" disabled={busy} onClick={() => void load()}>
					Read saved data again
				</button>
			)}
			{data && !pending && !review && (
				<>
					{data.drafts.length > 0 && (
						<details className="form-section expand-group">
							<summary>
								<ChevronDown size={18} aria-hidden="true" />
								Saved service-data drafts
							</summary>
							<div className="accordion-body">
								<CollectionTable
									label="Service-data drafts"
									rows={data.drafts.map((draft) => ({
										id: draft.id,
										name: String(
											draft.sections[0]?.values.filename ||
												draft.sections[0]?.values.service ||
												"Service-data selection",
										),
										description: String(draft.sections[0]?.values.action),
										version: String(draft.revision),
										details: [["Draft reference", draft.id]],
										actions: (
											<button
												type="button"
												disabled={locked}
												onClick={() => void run(() => resume(draft))}
											>
												Resume draft
											</button>
										),
									}))}
								/>
							</div>
						</details>
					)}
					<CollectionTable
						label="Saved service data"
						emptyMessage="No previous service data has been kept for this sandbox."
						columnLabels={{
							name: "Service",
							description: "Saved at",
							version: "Reason",
						}}
						keepVersionOnNarrow
						rows={data.entries.map((row) => ({
							id: row.id,
							name: row.service,
							description: savedAt(row.time),
							version: reasons[row.reason] || row.reason,
							details: [
								["Saved at", row.time],
								["Source image", row.image],
								["Image identity", row.image_id || "Unavailable"],
								["Applied profile", row.profile_digest],
								["Saved copy", row.id],
								...Object.entries(row.volumes).map(
									([key, value]): [string, string] => [
										key,
										`${value.target} · ${value.volume}`,
									],
								),
							],
							actions: (
								<button
									type="button"
									disabled={locked}
									onClick={() => choose(row)}
									aria-label={`Choose ${row.service} saved at ${row.time}`}
								>
									Select
								</button>
							),
						}))}
					/>
					{values.saved && (
						<section
							className="settings-panel form-section"
							ref={target}
							tabIndex={-1}
							aria-label="Selected service data"
						>
							<h2>
								{selected
									? `${selected.service} · ${savedAt(selected.time)}`
									: "Saved copy unavailable"}
							</h2>
							{!selected ? (
								<p role="alert">
									The selected copy is no longer available. Your draft is kept;
									choose another saved copy.
								</p>
							) : (
								<>
									<div className="transfer-fields">
										<div className="field">
											<label htmlFor="service-data-action">Action</label>
											<select
												id="service-data-action"
												disabled={locked}
												value={values.action}
												onChange={(event) =>
													edit({
														...values,
														action: event.target.value as Values["action"],
													})
												}
											>
												<option value="service-data-export">
													Export a data volume
												</option>
												<option
													value="service-data-restore"
													disabled={!selected.targets.length}
												>
													Restore into a service
												</option>
											</select>
										</div>
										{values.action === "service-data-export" ? (
											<>
												<div className="field">
													<label htmlFor="service-data-volume">
														Data volume
													</label>
													<select
														id="service-data-volume"
														disabled={locked}
														value={values.volume}
														onChange={(event) =>
															edit({ ...values, volume: event.target.value })
														}
													>
														{Object.entries(selected.volumes).map(
															([key, value]) => (
																<option key={key} value={key}>
																	{key} · {value.target}
																</option>
															),
														)}
													</select>
												</div>
												<div className="field">
													<label htmlFor="service-data-directory">
														Archive folder on this computer
													</label>
													<input
														id="service-data-directory"
														disabled={locked}
														value={values.directory}
														onChange={(event) =>
															edit({ ...values, directory: event.target.value })
														}
													/>
													<button
														type="button"
														disabled={locked}
														onClick={() => setPicker(true)}
													>
														Browse folder…
													</button>
												</div>
												<div className="field">
													<label htmlFor="service-data-filename">
														New archive filename
													</label>
													<input
														id="service-data-filename"
														disabled={locked}
														value={values.filename}
														onChange={(event) =>
															edit({ ...values, filename: event.target.value })
														}
													/>
													<p className="field-help">
														Use a new .tar filename. Existing files and running
														services are kept.
													</p>
												</div>
											</>
										) : (
											<div className="field">
												<label htmlFor="service-data-target">
													Restore into
												</label>
												<select
													id="service-data-target"
													disabled={locked}
													value={values.service}
													onChange={(event) =>
														edit({ ...values, service: event.target.value })
													}
												>
													{selected.targets.map((value) => (
														<option key={value} value={value}>
															{value}
														</option>
													))}
												</select>
												<p className="field-help">
													This service stops during restore. Its current data is
													kept as another recovery copy. Review the volume
													mapping and effects before applying.
												</p>
											</div>
										)}
									</div>
									{!selected.targets.length && (
										<p className="field-help">
											No current service declares all saved volume keys. Export
											this data, or add a compatible service in Container
											profile before restoring.
										</p>
									)}
								</>
							)}
						</section>
					)}
				</>
			)}
			{pending ? (
				<section className="settings-panel form-section">
					<h2>Unconfirmed service-data operation</h2>
					<p>
						Check Jobs or retry this exact submission. Its operation will not be
						repeated automatically.
					</p>
				</section>
			) : (
				review && (
					<section className="settings-panel form-section">
						<h2>
							Review{" "}
							{review.action === "service-data-export" ? "export" : "restore"}
						</h2>
						{review.summary.map((line) => (
							<p key={line}>{line}</p>
						))}
					</section>
				)
			)}
			{save.error && (
				<div role="alert" className="error">
					<p>{save.error}</p>
					<button
						type="button"
						disabled={locked}
						onClick={() => writer.retry()}
					>
						Retry save
					</button>
					<button
						type="button"
						disabled={locked}
						onClick={() => writer.fork(newID())}
					>
						Save as new draft
					</button>
				</div>
			)}
			{picker && (
				<DirectoryPicker
					initial={values.directory}
					onCancel={() => setPicker(false)}
					onSelect={(directory) => {
						edit({ ...values, directory });
						setPicker(false);
					}}
				/>
			)}
			{discard && (
				<DiscardDialog
					name={name}
					kind="service data"
					busy={busy}
					error={error}
					localOnly={!!writer.failure}
					onCancel={() => setDiscard(false)}
					onDiscard={() => void run(remove)}
				/>
			)}
			<footer className="draft-footer lifecycle-actions" ref={footer}>
				<button
					type="button"
					disabled={
						busy ||
						!!recoveryError ||
						(!pending &&
							!review &&
							!values.saved &&
							!save.revision &&
							!save.error)
					}
					onClick={
						pending
							? onBack
							: review
								? () => setReview(null)
								: () => setDiscard(true)
					}
				>
					{pending
						? "Back"
						: review
							? "Back to editing"
							: "Discard this draft…"}
				</button>
				<span>
					{save.saving
						? "Saving…"
						: save.revision
							? "Service-data draft saved on this computer"
							: ""}
				</span>
				<button
					type="button"
					className="primary"
					disabled={
						busy ||
						!!recoveryError ||
						(!pending && !review && (!selected || !!save.error))
					}
					onClick={() => void run(pending || review ? submit : inspect)}
				>
					{busy
						? "Working…"
						: pending
							? "Retry exact submission"
							: review
								? "Apply reviewed operation"
								: "Review service-data operation"}
				</button>
			</footer>
		</div>
	);
}
