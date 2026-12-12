import { ArrowLeft, LoaderCircle, Search } from "lucide-react";
import { type RefObject, useEffect, useRef, useState } from "react";
import { APIError, api, newID } from "./api";
import { DraftQueue } from "./draftQueue";
import { DiscardDialog } from "./SettingsView";
import type { Draft, Job, Values } from "./types";
import { useActionError } from "./useActionError";
import { useFooterSpace } from "./useFooterSpace";

interface Model {
	id: string;
	provider: string;
	name?: string;
	input?: string[];
	reasoning?: boolean;
	contextWindow?: number;
}
interface Source {
	ports?: string;
	id: string;
	kind: string;
	provider: string;
	label: string;
}
interface Metadata {
	name: string;
	instance: string;
	sources: Source[];
	approval_model: string;
	drafts: Pick<Draft, "id" | "revision" | "instance" | "updated">[];
}
interface Review {
	id: string;
	instance: string;
	title: string;
	action: "select" | "approval" | "refresh" | "test" | "configure";
	source: string;
	before: string;
	after: string;
	deployment: string;
	profile_id: string;
	notes: string[];
}
const initial: Values = {
	source: "",
	provider: "",
	model: "",
	deployment: "",
	profile_id: "",
};

export function ModelsView({
	name,
	expectedInstance,
	guard,
	onBack,
	onJob,
	onConnections,
}: {
	name: string;
	expectedInstance?: string;
	guard: RefObject<(() => Promise<void>) | null>;
	onBack: () => void;
	onJob: (job: Job) => void;
	onConnections?: () => void;
}) {
	const base = `/api/sandboxes/${encodeURIComponent(name)}/models`;
	const [data, setData] = useState<Metadata | null>(null);
	const generation = useRef("");
	const [values, setValues] = useState<Values>(initial);
	const snapshot = useRef<Values>(initial);
	const [identity, setIdentity] = useState({ id: newID(), revision: 0 });
	const [saving, setSaving] = useState(false);
	const [saveError, setSaveError] = useState("");
	const [error, setError, errorRef] = useActionError<HTMLParagraphElement>();
	const [catalogueError, setCatalogueError] = useState("");
	const [models, setModels] = useState<Model[]>([]);
	const [loading, setLoading] = useState(false);
	const [readRevision, setReadRevision] = useState(0);
	const catalogueTail = useRef<Promise<void>>(Promise.resolve());
	const [query, setQuery] = useState("");
	const [review, setReview] = useState<Review | null>(null);
	const [busy, setBusy] = useState(false);
	const [submitted, setSubmitted] = useState(false);
	const [discard, setDiscard] = useState<Pick<
		Draft,
		"id" | "revision" | "instance" | "updated"
	> | null>(null);
	const admissionPending = useRef(false);
	const invocation = useRef(newID());
	const live = useRef(true);
	const catalogueRequest = useRef(0);
	const footer = useFooterSpace();
	const queue = useRef<DraftQueue | null>(null);
	if (!queue.current)
		queue.current = new DraftQueue(
			identity,
			(id, sections) =>
				api<Draft>(`${base}/draft`, {
					...id,
					instance: generation.current,
					values: sections[0].values,
				}).then((saved) => {
					if (live.current)
						setData((value) =>
							value
								? {
										...value,
										drafts: [
											{
												id: saved.id,
												revision: saved.revision,
												instance: saved.instance,
												updated: saved.updated,
											},
											...value.drafts.filter((draft) => draft.id !== saved.id),
										],
									}
								: value,
						);
					return saved;
				}),
			(status) => {
				if (live.current) {
					setIdentity(status.identity);
					setSaving(status.saving);
					setSaveError(status.error);
				}
			},
		);
	const writer = queue.current;
	guard.current = () => writer.flush();
	useEffect(() => {
		live.current = true;
		let active = true;
		void api<Metadata>(base)
			.then((value) => {
				if (!active) return;
				if (expectedInstance && value.instance !== expectedInstance)
					throw new Error(
						"This sandbox was replaced. Open its current Models from Sandboxes; the previous setup is kept.",
					);
				setData(value);
				generation.current = value.instance;
				const selected = value.sources[0]?.id || "approval";
				const next = {
					...initial,
					source: selected,
					model: selected === "approval" ? "current" : "",
				};
				snapshot.current = next;
				setValues(next);
			})
			.catch((reason) => {
				if (active) setError(String(reason));
			});
		function protect(event: BeforeUnloadEvent) {
			if (writer.pending || writer.failure || admissionPending.current) {
				event.preventDefault();
				event.returnValue = "";
			}
		}
		window.addEventListener("beforeunload", protect);
		return () => {
			active = false;
			live.current = false;
			catalogueRequest.current += 1;
			window.removeEventListener("beforeunload", protect);
		};
	}, [base, writer, expectedInstance, setError]);
	const sourceID = String(values.source);
	const adapter =
		data?.sources.find((row) => row.id === sourceID)?.kind === "adapter";
	useEffect(() => {
		if (!sourceID || !generation.current) return;
		if (adapter) {
			catalogueRequest.current += 1;
			setModels([]);
			setLoading(false);
			setCatalogueError("");
			return;
		}
		if (readRevision > 0) setError("");
		let active = true;
		const request = ++catalogueRequest.current;
		setLoading(true);
		setCatalogueError("");
		setModels([]);
		const previous = catalogueTail.current;
		catalogueTail.current = (async () => {
			await previous;
			if (!active) return;
			try {
				const result = await api<{ models: Model[]; warning?: string }>(
					`${base}/catalogue`,
					{
						instance: generation.current,
						source: sourceID,
					},
				);
				if (active && request === catalogueRequest.current) {
					setModels(result.models);
					setCatalogueError(result.warning || "");
				}
			} catch (reason) {
				if (active && request === catalogueRequest.current)
					setCatalogueError(String(reason));
			} finally {
				if (active && request === catalogueRequest.current) setLoading(false);
			}
		})();
		return () => {
			active = false;
		};
	}, [base, sourceID, readRevision, adapter, setError]);
	function change(next: Values) {
		snapshot.current = next;
		setValues(next);
		writer.queue([{ section: "model-choice", values: next }]);
	}
	async function recover(id: string, asNew = false) {
		setBusy(true);
		setError("");
		try {
			await writer.flush();
			const saved = await api<Draft>(`/api/drafts/${id}`);
			if (!live.current) return;
			if (
				saved.name !== `@models:${name}` ||
				(saved.instance !== generation.current && !asNew) ||
				saved.sections.length !== 1 ||
				saved.sections[0].section !== "model-choice"
			)
				throw new Error(
					"This model draft belongs to another sandbox instance or form. Its contents are kept; select a current model draft.",
				);
			writer.adopt(
				asNew
					? { id: newID(), revision: 0 }
					: { id: saved.id, revision: saved.revision },
			);
			snapshot.current = { ...initial, ...saved.sections[0].values };
			setValues(snapshot.current);
			if (asNew)
				writer.queue([{ section: "model-choice", values: snapshot.current }]);
		} catch (reason) {
			if (live.current) setError(String(reason));
		} finally {
			if (live.current) setBusy(false);
		}
	}
	async function preview(
		action: "select" | "approval" | "refresh" | "test" | "configure",
	) {
		setBusy(true);
		setError("");
		try {
			await catalogueTail.current;
			if (writer.identity.revision === 0)
				writer.queue([{ section: "model-choice", values: snapshot.current }]);
			await writer.flush();
			const result = await api<Review>(`${base}/review`, {
				instance: generation.current,
				draft: writer.identity.id,
				revision: writer.identity.revision,
				action,
			});
			if (live.current) {
				setReview(result);
				setSubmitted(false);
				invocation.current = newID();
			}
		} catch (reason) {
			if (live.current) setError(String(reason));
		} finally {
			if (live.current) setBusy(false);
		}
	}
	async function apply() {
		if (!review) return;
		setBusy(true);
		setSubmitted(true);
		setError("");
		admissionPending.current = true;
		try {
			const job = await api<Job>(`${base}/apply`, {
				review: review.id,
				invocation: invocation.current,
				instance: review.instance,
			});
			admissionPending.current = false;
			if (live.current) onJob(job);
		} catch (reason) {
			if (reason instanceof APIError && reason.admission === "not-admitted") {
				admissionPending.current = false;
				if (live.current) setSubmitted(false);
			}
			if (live.current)
				setError(
					`${reason} Check Jobs or retry this exact submission. Nothing is repeated automatically.`,
				);
		} finally {
			if (live.current) setBusy(false);
		}
	}
	async function discardDraft() {
		if (!discard) return;
		setBusy(true);
		setError("");
		try {
			const current = discard.id === writer.identity.id;
			if (current) await writer.flush();
			const target = current ? writer.identity : discard;
			const previous = target.id;
			await api(`/api/drafts/${previous}/discard`, {
				revision: target.revision,
			});
			if (!live.current) return;
			if (current) {
				writer.adopt({ id: newID(), revision: 0 });
				const selected = data?.sources[0]?.id || "approval";
				snapshot.current = {
					...initial,
					source: selected,
					model: selected === "approval" ? "current" : "",
				};
				setValues(snapshot.current);
			}
			setData((value) =>
				value
					? {
							...value,
							drafts: value.drafts.filter((draft) => draft.id !== previous),
						}
					: value,
			);
			setDiscard(null);
		} catch (reason) {
			if (live.current) setError(String(reason));
		} finally {
			if (live.current) setBusy(false);
		}
	}
	const source = data?.sources.find((row) => row.id === sourceID);
	const approval = sourceID === "approval";
	const available = approval
		? [
				{ id: "current", provider: "", name: "Use current chat model" },
				...models,
			]
		: models;
	const filtered = available.filter((model) =>
		`${model.provider} ${model.id} ${model.name || ""}`
			.toLocaleLowerCase()
			.includes(query.toLocaleLowerCase()),
	);
	const choice = available.find(
		(model) => model.id === values.model && model.provider === values.provider,
	);
	return (
		<div className="settings-page models-detail">
			<button
				type="button"
				className="breadcrumb"
				disabled={busy}
				onClick={onBack}
			>
				<ArrowLeft size={20} /> Sandboxes
			</button>
			<h1>{review ? review.title : "Models"}</h1>
			<p className="subtitle">
				{name} ·{" "}
				{review
					? "Review the exact model operation before applying it."
					: "Choose chat and approval models from this sandbox’s configured connections."}
			</p>
			{error ? (
				<p
					role="alert"
					className="error action-error"
					ref={errorRef}
					tabIndex={-1}
				>
					{error}
				</p>
			) : null}
			{saveError ? (
				<div role="alert" className="error">
					<p>{saveError}</p>
					<button type="button" onClick={() => writer.retry()}>
						Retry saving
					</button>
					<button type="button" onClick={() => writer.fork(newID())}>
						Save as new draft
					</button>
				</div>
			) : null}
			{review ? (
				<>
					<section className="form-section">
						<h2>
							{review.action === "test" ? "Test request" : "Model choice"}
						</h2>
						<dl className="creation-summary">
							<div>
								<dt>Source</dt>
								<dd>{review.source}</dd>
							</div>
							<div>
								<dt>{review.action === "test" ? "Status" : "Current"}</dt>
								<dd>{review.before}</dd>
							</div>
							<div>
								<dt>{review.action === "test" ? "Model" : "Proposed"}</dt>
								<dd>{review.after}</dd>
							</div>
							{review.deployment ? (
								<div>
									<dt>Azure deployment</dt>
									<dd>{review.deployment}</dd>
								</div>
							) : null}
							{review.profile_id ? (
								<div>
									<dt>Bedrock inference profile</dt>
									<dd>{review.profile_id}</dd>
								</div>
							) : null}
						</dl>
					</section>
					<section className="form-section">
						<h2>
							{review.action === "test"
								? "Before you send"
								: "What this changes"}
						</h2>
						{review.notes.map((note) => (
							<p key={note}>{note}</p>
						))}
					</section>
				</>
			) : (
				<>
					{data?.drafts.length ? (
						<details className="form-section">
							<summary>Saved model drafts</summary>
							{data.drafts.map((draft) => (
								<p key={draft.id} className="model-draft-row">
									<button
										type="button"
										disabled={busy}
										onClick={() =>
											void recover(
												draft.id,
												draft.instance !== generation.current,
											)
										}
									>
										{draft.instance !== generation.current
											? "Recover as new draft"
											: "Resume draft"}{" "}
										· {new Date(draft.updated * 1000).toLocaleString()}
									</button>
									<button
										type="button"
										disabled={busy}
										onClick={() => setDiscard(draft)}
									>
										Discard saved draft…
									</button>
								</p>
							))}
						</details>
					) : null}
					<section className="form-section">
						<h2>Connection</h2>
						{onConnections ? (
							<button type="button" disabled={busy} onClick={onConnections}>
								Manage connections
							</button>
						) : null}
						<div className="field">
							<label htmlFor="model-source">Model source</label>
							<select
								id="model-source"
								disabled={busy || !data}
								value={sourceID}
								onChange={(event) =>
									change({ ...snapshot.current, source: event.target.value })
								}
							>
								{data?.sources.map((item) => (
									<option value={item.id} key={item.id}>
										{item.kind === "local"
											? item.ports
												? `Local servers · ${item.ports}`
												: "Local servers"
											: item.label}
									</option>
								))}
								<option value="approval">Approval reviewer</option>
								{sourceID && sourceID !== "approval" && !source ? (
									<option value={sourceID}>Saved source: {sourceID}</option>
								) : null}
							</select>
						</div>
						{!data?.sources.length ? (
							<p className="quiet">
								No chat-model connection is configured. Use Manage connections
								to add a hosted provider, or configure a local server in
								Settings.
							</p>
						) : null}
					</section>
					{adapter ? (
						<section className="form-section">
							<h2>Custom adapter setup</h2>
							<p>
								This adapter manages its own Pi model configuration. Review its
								setup, then reload Pi or FrostPi to choose its models.
							</p>
							<p className="quiet">
								Your saved model choices stay in this draft. Setup uses this
								sandbox’s applied adapter and settings.
							</p>
						</section>
					) : (
						<section className="form-section">
							<h2>{approval ? "Approval models" : "Chat models"}</h2>
							<div className="model-catalogue-actions">
								<button
									type="button"
									disabled={busy || loading || !data}
									onClick={() => setReadRevision((value) => value + 1)}
								>
									Reload saved list
								</button>
								{!approval ? (
									<button
										type="button"
										disabled={busy || !source || !!saveError}
										onClick={() => void preview("refresh")}
									>
										Refresh from server…
									</button>
								) : null}
								{source?.kind === "hosted" ? (
									<button
										type="button"
										disabled={busy || !!saveError || !choice}
										onClick={() => void preview("test")}
									>
										Review model test
									</button>
								) : null}
							</div>
							<label className="search-box">
								<Search size={20} />
								<input
									aria-label="Find a model"
									value={query}
									placeholder="Find a model…"
									onChange={(event) => setQuery(event.target.value)}
								/>
							</label>
							{loading ? (
								<p role="status">
									<LoaderCircle size={20} className="spin" /> Reading saved
									catalogue…
								</p>
							) : null}
							{catalogueError ? (
								<p className="error" role="alert">
									{catalogueError}
								</p>
							) : null}
							<fieldset className="model-choices" aria-label="Available models">
								{filtered.map((model) => (
									<label
										key={`${model.provider}/${model.id}`}
										className="model-choice"
									>
										<input
											type="radio"
											name="selected-model"
											disabled={busy}
											checked={
												model.id === values.model &&
												model.provider === values.provider
											}
											onChange={() =>
												change({
													...snapshot.current,
													provider: model.provider,
													model: model.id,
												})
											}
										/>
										<span>
											<strong>{model.name || model.id}</strong>
											<code>
												{model.provider ? `${model.provider}/` : ""}
												{model.id}
											</code>
											<small>
												{[
													model.input?.includes("image")
														? "Accepts images"
														: "",
													model.reasoning ? "Supports thinking" : "",
													model.contextWindow
														? model.contextWindow.toLocaleString() +
															" context tokens"
														: "",
												]
													.filter(Boolean)
													.join(" · ")}
											</small>
										</span>
									</label>
								))}
							</fieldset>
							{values.model && !choice && !loading ? (
								<p className="notice">
									Your saved choice,{" "}
									{values.provider ? `${values.provider}/` : ""}
									{String(values.model)}, is kept in this draft. It is not
									available in this catalogue; refresh the source or choose
									another model.
								</p>
							) : null}
							{!filtered.length && !loading ? (
								<p className="quiet">
									{query
										? "No models match this search."
										: approval || !source
											? "No saved models."
											: "No saved models. Choose Refresh from server to look for models."}
								</p>
							) : null}
						</section>
					)}
					{source?.kind === "hosted" && source.provider === "azure" ? (
						<section className="form-section">
							<h2>Azure deployment</h2>
							<div className="field">
								<label htmlFor="azure-deployment">Deployment name</label>
								<input
									id="azure-deployment"
									disabled={busy}
									value={String(values.deployment)}
									onChange={(event) =>
										change({
											...snapshot.current,
											deployment: event.target.value,
										})
									}
								/>
								<p className="field-help">
									Use the deployment name configured for this Azure connection.
								</p>
							</div>
						</section>
					) : null}
					{source?.kind === "hosted" && source.provider === "amazon-bedrock" ? (
						<section className="form-section">
							<h2>Bedrock inference profile</h2>
							<div className="field">
								<label htmlFor="bedrock-profile">
									Profile ID or ARN · optional
								</label>
								<input
									id="bedrock-profile"
									disabled={busy}
									value={String(values.profile_id)}
									onChange={(event) =>
										change({
											...snapshot.current,
											profile_id: event.target.value,
										})
									}
								/>
								<p className="field-help">
									Leave empty to use the catalogue model ID.
								</p>
							</div>
						</section>
					) : null}
				</>
			)}
			<footer ref={footer} className="draft-footer lifecycle-actions">
				<span>
					{saving
						? "Saving model draft…"
						: identity.revision
							? "Model draft saved"
							: "Your settings draft stays separate"}
				</span>
				{!review && identity.revision ? (
					<button
						type="button"
						disabled={busy}
						onClick={() =>
							setDiscard({
								...identity,
								instance: generation.current,
								updated: Date.now() / 1000,
							})
						}
					>
						Discard model draft…
					</button>
				) : null}
				<button
					type="button"
					disabled={busy}
					onClick={
						review && !submitted
							? () => {
									setReview(null);
									setError("");
								}
							: onBack
					}
				>
					{review && !submitted ? "Back to models" : "Back"}
				</button>
				<button
					type="button"
					className="primary"
					disabled={
						busy || !!saveError || !data || (!review && !choice && !adapter)
					}
					onClick={() =>
						void (review
							? apply()
							: preview(
									adapter ? "configure" : approval ? "approval" : "select",
								))
					}
				>
					{busy ? <LoaderCircle size={18} className="spin" /> : null}
					{review
						? submitted
							? "Retry same submission"
							: review.action === "test"
								? "Send test request"
								: "Apply model operation"
						: adapter
							? "Review adapter setup"
							: "Review model choice"}
				</button>
			</footer>
			{discard ? (
				<DiscardDialog
					kind="model"
					name={`${name} · ${new Date(discard.updated * 1000).toLocaleString()}`}
					busy={busy}
					error={error}
					onCancel={() => setDiscard(null)}
					onDiscard={() => void discardDraft()}
				/>
			) : null}
		</div>
	);
}
