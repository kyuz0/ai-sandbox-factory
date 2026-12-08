import { ArrowLeft, Check, Info, LoaderCircle, RotateCw } from "lucide-react";
import { type RefObject, useEffect, useRef, useState } from "react";
import { api, newID } from "./api";
import { DraftQueue } from "./draftQueue";
import { ControlFields } from "./Fields";
import { changedCategories, changedForms, display } from "./forms";
import type {
	Draft,
	Job,
	Review,
	ReviewGroup,
	SettingsData,
	Value,
	Values,
} from "./types";
import { useFooterSpace } from "./useFooterSpace";

function ReviewRows({ groups }: { groups: ReviewGroup[] }) {
	return (
		<>
			{groups.map((group) => (
				<section className="review-group" key={group.id}>
					<h3>{group.label}</h3>
					{(group.changes || []).map((row) => (
						<div className="review-row" key={row.label}>
							<strong>{row.label}</strong>
							<span>{display(row.before, row.choices)}</span>
							<span className="proposed">
								{display(row.after, row.choices)}
							</span>
						</div>
					))}
					{group.children ? <ReviewRows groups={group.children} /> : null}
				</section>
			))}
		</>
	);
}

export function DiscardDialog({
	name,
	busy,
	onCancel,
	onDiscard,
	error,
	kind = "settings",
}: {
	name: string;
	busy: boolean;
	onCancel: () => void;
	onDiscard: () => void;
	error: string;
	kind?: "settings" | "creation" | "model" | "connection" | "library";
}) {
	const dialog = useRef<HTMLDialogElement>(null);
	useEffect(() => {
		const current = dialog.current;
		const previous = document.activeElement;
		current?.showModal();
		return () => {
			current?.close();
			if (previous instanceof HTMLElement && previous.isConnected)
				previous.focus();
		};
	}, []);
	return (
		<dialog
			ref={dialog}
			className="modal"
			aria-labelledby="discard-title"
			onCancel={(event) => {
				event.preventDefault();
				if (!busy) onCancel();
			}}
		>
			<h2 id="discard-title">Discard this {kind} draft?</h2>
			<p>
				This removes the {kind} draft for {name}. Other drafts and saved sandbox
				settings are kept.
			</p>
			{error ? (
				<p role="alert" className="error">
					{error}
				</p>
			) : null}
			<div className="modal-actions">
				<button type="button" disabled={busy} onClick={onCancel}>
					Keep editing
				</button>
				<button
					type="button"
					disabled={busy}
					className="danger"
					onClick={onDiscard}
				>
					{busy ? "Discarding…" : "Discard this draft"}
				</button>
			</div>
		</dialog>
	);
}

export function SettingsView({
	data,
	onBack,
	onJob,
	guard,
	onModels,
	onConnections,
}: {
	data: SettingsData;
	onBack: () => void;
	onJob: (job: Job) => void;
	guard: RefObject<(() => Promise<void>) | null>;
	onModels?: () => void;
	onConnections?: () => void;
}) {
	const [area, setArea] = useState("network-settings");
	const [edits, setEdits] = useState<Record<string, Values>>({});
	const editSnapshot = useRef<Record<string, Values>>({});
	const [draftInfo, setDraftInfo] = useState(() => ({
		id: newID(),
		revision: 0,
	}));
	const [saving, setSaving] = useState(false);
	const [error, setError] = useState("");
	const [saveError, setSaveError] = useState("");
	const [review, setReview] = useState<Review | null>(null);
	const [reviewing, setReviewing] = useState(false);
	const invocation = useRef<{ review: string; id: string } | null>(null);
	const [submitting, setSubmitting] = useState(false);
	const [busy, setBusy] = useState(false);
	const [discard, setDiscard] = useState(false);
	const [discardError, setDiscardError] = useState("");
	const footer = useFooterSpace();
	const [savedDrafts, setSavedDrafts] = useState(data.drafts);
	const mounted = useRef(true);
	const action = useRef(0);
	const editVersion = useRef(0);
	const queue = useRef<DraftQueue | null>(null);
	if (!queue.current)
		queue.current = new DraftQueue(
			draftInfo,
			(identity, sections) =>
				api<Draft>(`/api/sandboxes/${encodeURIComponent(data.name)}/draft`, {
					...identity,
					instance: data.instance,
					sections,
				}),
			(status) => {
				if (mounted.current) {
					setDraftInfo(status.identity);
					setSaving(status.saving);
					setSaveError(status.error);
				}
			},
		);
	const writer = queue.current;
	const forms = changedForms(data.controls, edits);
	const categories = changedCategories(data.controls, forms);
	const changes = forms.reduce(
		(sum, form) =>
			sum +
			Object.keys(form.values).filter((key) => key !== "settings_revision")
				.length,
		0,
	);
	const active = data.categories.find((category) => category.id === area);
	const controls = data.controls.filter((control) => control.category === area);
	guard.current = () => writer.flush();

	useEffect(() => {
		mounted.current = true;
		function protectPending(event: BeforeUnloadEvent) {
			if (writer.pending || writer.failure) {
				event.preventDefault();
				event.returnValue = "";
			}
		}
		window.addEventListener("beforeunload", protectPending);
		return () => {
			mounted.current = false;
			action.current += 1;
			window.removeEventListener("beforeunload", protectPending);
		};
	}, [writer]);

	function change(section: string, key: string, value: Value) {
		const next = {
			...editSnapshot.current,
			[section]: { ...editSnapshot.current[section], [key]: value },
		};
		editSnapshot.current = next;
		editVersion.current += 1;
		setEdits(next);
		writer.queue(changedForms(data.controls, next));
	}

	async function recover(id: string) {
		const owner = ++action.current;
		setBusy(true);
		try {
			await writer.flush();
			const saved = await api<Draft>(`/api/drafts/${id}`);
			if (!mounted.current || owner !== action.current) return;
			if (saved.instance !== data.instance)
				throw new Error(
					"This draft belongs to the previous sandbox instance. It is kept for recovery; it cannot be applied to this recreated sandbox.",
				);
			const values = Object.fromEntries(
				saved.sections.map((form) => [form.section, form.values]),
			);
			writer.adopt({ id: saved.id, revision: saved.revision });
			editSnapshot.current = values;
			setEdits(values);
			setError("");
		} catch (reason) {
			if (mounted.current && owner === action.current) setError(String(reason));
		} finally {
			if (mounted.current && owner === action.current) setBusy(false);
		}
	}

	async function preview() {
		const owner = ++action.current;
		setReviewing(true);
		try {
			await writer.flush();
			const version = editVersion.current;
			const sections = changedForms(data.controls, editSnapshot.current);
			const next = await api<Review>(
				`/api/sandboxes/${encodeURIComponent(data.name)}/preview`,
				{ instance: data.instance, sections },
			);
			if (!mounted.current || owner !== action.current) return;
			if (version !== editVersion.current) {
				setError(
					"Your newer edits were kept. Review all changes again to include them.",
				);
				return;
			}
			setReview(next);
			setError("");
		} catch (reason) {
			if (mounted.current && owner === action.current)
				setError(reason instanceof Error ? reason.message : String(reason));
		} finally {
			if (mounted.current && owner === action.current) setReviewing(false);
		}
	}

	async function applyReview() {
		if (!review || submitting) return;
		const owner = ++action.current;
		if (invocation.current?.review !== review.id)
			invocation.current = { review: review.id, id: newID() };
		const submission = invocation.current;
		setSubmitting(true);
		try {
			const job = await api<Job>(
				`/api/sandboxes/${encodeURIComponent(data.name)}/apply`,
				{
					review: submission.review,
					invocation: submission.id,
					instance: data.instance,
				},
			);
			if (mounted.current && owner === action.current) onJob(job);
		} catch (reason) {
			if (mounted.current && owner === action.current)
				setError(
					`${reason instanceof Error ? reason.message : String(reason)} Your draft is kept. Retrying this submission checks the same invocation; it does not start another copy. You can also check Jobs.`,
				);
		} finally {
			if (mounted.current && owner === action.current) setSubmitting(false);
		}
	}

	async function discardDraft() {
		setDiscardError("");
		const owner = ++action.current;
		setBusy(true);
		try {
			await writer.flush();
			const current = { ...writer.identity };
			await api(`/api/drafts/${current.id}/discard`, {
				revision: current.revision,
			});
			if (!mounted.current || owner !== action.current) return;
			setSavedDrafts((previous) =>
				previous.filter((row) => row.id !== current.id),
			);
			writer.adopt({ id: newID(), revision: 0 });
			editSnapshot.current = {};
			setEdits({});
			setDiscard(false);
		} catch (reason) {
			if (mounted.current && owner === action.current)
				setDiscardError(
					reason instanceof Error ? reason.message : String(reason),
				);
		} finally {
			if (mounted.current && owner === action.current) setBusy(false);
		}
	}

	return (
		<div className="settings-page">
			<button
				type="button"
				className="breadcrumb"
				disabled={submitting}
				onClick={review ? () => setReview(null) : onBack}
			>
				<ArrowLeft size={20} /> Sandboxes / {data.name}
				{review ? " / Settings" : ""}
			</button>
			<h1>{review ? "Review changes" : "Sandbox settings"}</h1>
			<p className="subtitle">
				{review
					? `${changes} changes across ${categories.size} areas will be reviewed together.`
					: "Changes stay in your draft until you review and apply them."}
			</p>
			{error ? (
				<div className="error" role="alert">
					{error}
				</div>
			) : null}
			{saveError ? (
				<div className="error" role="alert">
					<span>{saveError} Your edits remain in this view.</span>
					<button type="button" onClick={() => writer.retry()}>
						Retry saving
					</button>
					<button type="button" onClick={() => writer.fork(newID())}>
						Save as new draft
					</button>
				</div>
			) : null}
			{review ? (
				<div className="review-layout">
					<div className="review-table">
						<div className="review-row review-head">
							<span>Setting</span>
							<span>Current</span>
							<span>Proposed</span>
						</div>
						<ReviewRows groups={review.review_groups || review.groups || []} />
					</div>
					<aside className="impact">
						<h2>What will happen</h2>
						{review.notes.map((note, index) => (
							<p className="impact-note" key={note}>
								{index === 0 ? <RotateCw size={26} /> : <Info size={24} />}
								<span>{note}</span>
							</p>
						))}
						{review.information?.length ? (
							<details className="explanation">
								<summary>Explain</summary>
								{review.information.map((note) => (
									<p key={note}>{note}</p>
								))}
							</details>
						) : null}
						<p className="notice">
							Applying starts one background job for this entire review. Your
							saved draft is kept, and Jobs records confirmed results if the
							browser disconnects.
						</p>
					</aside>
				</div>
			) : (
				<div className="settings-layout">
					<nav className="settings-areas" aria-label="Settings areas">
						<h2>Settings areas</h2>
						{data.categories.map((category) => (
							<button
								type="button"
								className={area === category.id ? "selected" : ""}
								aria-current={area === category.id ? "page" : undefined}
								onClick={() => setArea(category.id)}
								key={category.id}
							>
								<span>{category.label}</span>
								{categories.has(category.id) ? <small>Changed</small> : null}
							</button>
						))}
					</nav>
					<fieldset disabled={busy} className="settings-form">
						<h2>{active?.label}</h2>
						{area === "models" &&
						onModels &&
						controls.some((control) => control.id === "models") ? (
							<section className="settings-model-actions">
								<h3>Chat and approval models</h3>
								<p>
									Choose from configured connections. Your unsaved settings are
									kept in their own draft and take effect after Apply.
								</p>
								<button type="button" onClick={onModels}>
									Choose models
								</button>
								{onConnections ? (
									<button type="button" onClick={onConnections}>
										Manage connections
									</button>
								) : null}
							</section>
						) : null}
						{savedDrafts.length ? (
							<details className="saved-drafts">
								<summary>Saved drafts ({savedDrafts.length})</summary>
								{savedDrafts.map((saved) => (
									<div key={saved.id} data-draft-id={saved.id}>
										<span>
											{new Date(saved.updated * 1000).toLocaleString()}
											{saved.instance !== data.instance
												? " · previous sandbox"
												: ""}
										</span>
										<button type="button" onClick={() => recover(saved.id)}>
											Resume draft
										</button>
									</div>
								))}
							</details>
						) : null}
						{controls.length ? (
							controls.map((control) => (
								<ControlFields
									key={control.id}
									control={control}
									edits={edits}
									onChange={change}
								/>
							))
						) : (
							<div className="empty-section">
								<h3>Available in the terminal manager</h3>
								<p>
									This area's dedicated setup is not included in the web
									prototype yet. Your existing configuration is kept.
								</p>
							</div>
						)}
					</fieldset>
				</div>
			)}
			<footer ref={footer} className="draft-footer">
				{review ? (
					<>
						<button
							type="button"
							disabled={submitting}
							onClick={() => setReview(null)}
						>
							Back to editing
						</button>
						<span>Your draft is kept.</span>
						<button
							type="button"
							className="primary"
							disabled={submitting}
							onClick={applyReview}
						>
							{submitting ? "Submitting…" : "Apply all changes"}
						</button>
					</>
				) : (
					<>
						<div className="draft-summary">
							<strong>
								{changes
									? `${changes} changes across ${categories.size} areas`
									: "No changes"}
							</strong>
							<span role="status">
								{saving ? (
									<LoaderCircle className="spin" size={18} />
								) : saveError ? (
									<Info size={18} />
								) : (
									<Check size={18} />
								)}
								{saving
									? "Saving draft…"
									: saveError
										? "Draft save needs attention"
										: draftInfo.revision
											? "Draft saved on this computer"
											: "Edits are saved on this computer"}
							</span>
						</div>
						<button
							type="button"
							onClick={() => {
								setDiscardError("");
								setDiscard(true);
							}}
							disabled={!changes || saving || busy || Boolean(saveError)}
						>
							Discard draft
						</button>
						<button
							type="button"
							className="primary"
							disabled={!changes || reviewing || saving || Boolean(saveError)}
							onClick={preview}
						>
							{reviewing ? "Preparing review…" : "Review all changes"}
						</button>
					</>
				)}
			</footer>
			{discard ? (
				<DiscardDialog
					name={data.name}
					error={discardError}
					busy={busy}
					onCancel={() => setDiscard(false)}
					onDiscard={discardDraft}
				/>
			) : null}
		</div>
	);
}
