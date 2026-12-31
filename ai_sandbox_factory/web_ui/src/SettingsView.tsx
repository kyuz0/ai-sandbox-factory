import { ArrowLeft, Check, Info, LoaderCircle, RotateCw } from "lucide-react";
import { type RefObject, useEffect, useRef, useState } from "react";
import { api, newID } from "./api";
import { DraftQueue } from "./draftQueue";
import { ControlFields } from "./Fields";
import {
	changedCategories,
	changedForms,
	display,
	flatten,
	withSearchKeyForms,
} from "./forms";
import { KeepEditing, LeavePasswords } from "./LeavePasswords";
import { TerminalDialog } from "./MaintenanceActions";
import { networkControls } from "./NetworkComparison";
import type { ServiceTab } from "./ServiceSetupView";
import { type FindSkills, SettingsSkills } from "./SettingsSkills";
import { keepAreaVisible } from "./settingsCategories";
import type {
	Draft,
	Job,
	Review,
	ReviewGroup,
	SettingsData,
	Value,
	Values,
} from "./types";
import { useActionError } from "./useActionError";
import { useFooterSpace } from "./useFooterSpace";

export function ReviewRows({ groups }: { groups: ReviewGroup[] }) {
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
					{group.file_diff ? (
						<details className="explanation">
							<summary>View profile diff</summary>
							<pre className="worker-diagnostic">{group.file_diff}</pre>
						</details>
					) : null}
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
	hasPrivatePassword = false,
	localOnly = false,
}: {
	name: string;
	busy: boolean;
	onCancel: () => void;
	onDiscard: () => void;
	error: string;
	kind?:
		| "settings"
		| "creation"
		| "model"
		| "connection"
		| "library"
		| "service setup"
		| "defaults"
		| "transfer"
		| "service data"
		| "package";
	hasPrivatePassword?: boolean;
	localOnly?: boolean;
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
			<h2 id="discard-title">
				{localOnly
					? "Discard these unsaved edits?"
					: `Discard this ${kind} draft?`}
			</h2>
			<div className="modal-body">
				<p>
					{localOnly
						? "This clears only unsaved edits in this form. Saved drafts and settings are kept."
						: `This removes the ${kind} draft for ${name}. Other drafts and saved settings are kept.`}
					{hasPrivatePassword
						? " This also clears entered credentials from this form."
						: ""}
				</p>
				{error ? (
					<p role="alert" className="error">
						{error}
					</p>
				) : null}
			</div>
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
					{busy
						? "Discarding…"
						: localOnly
							? "Discard unsaved edits"
							: "Discard this draft"}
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
	onScratch,
	onConnections,
	onCopySignIn,
	jobs,
	submitLibrary,
	onServiceSetup,
}: {
	data: SettingsData;
	onBack: () => void;
	onJob: (job: Job) => void;
	guard: RefObject<(() => Promise<void>) | null>;
	onModels?: () => void;
	onScratch: () => void;
	onConnections?: () => void;
	onCopySignIn: () => void;
	jobs: Job[];
	submitLibrary: FindSkills;
	onServiceSetup?: (tab: ServiceTab) => void;
}) {
	const [signingIn, setSigningIn] = useState(false);
	const [area, setArea] = useState("network-settings");
	const [edits, setEdits] = useState<Record<string, Values>>({});
	const editSnapshot = useRef<Record<string, Values>>({});
	const [draftInfo, setDraftInfo] = useState(() => ({
		id: newID(),
		revision: 0,
	}));
	const [saving, setSaving] = useState(false);
	const [error, setError, errorRef] = useActionError<HTMLDivElement>();
	const savedControls = flatten(data.controls);
	const savedHosts = savedControls
		.find((control) => control.id === "connector:ssh")
		?.fields.find((field) => field.key === "hosts")?.value;
	const savedAdvisors = savedControls
		.find((control) => control.id === "advisors")
		?.fields.find((field) => field.key === "providers")?.value;
	const hasSavedSSH = Array.isArray(savedHosts) && savedHosts.length > 0;
	const hasSavedAdvisors =
		Array.isArray(savedAdvisors) && savedAdvisors.length > 0;
	const [saveError, setSaveError] = useState("");
	const [review, setReview] = useState<Review | null>(null);
	const [reviewing, setReviewing] = useState(false);
	const invocation = useRef<{ review: string; id: string } | null>(null);
	const [submitting, setSubmitting] = useState(false);
	const [busy, setBusy] = useState(false);
	const [discard, setDiscard] = useState(false);
	const [discardError, setDiscardError] = useState("");
	const [password, setPassword] = useState("");
	const privatePassword = useRef("");
	const [searchKeys, setSearchKeys] = useState<Record<string, string>>({});
	const privateSearch = useRef<Record<string, string>>({});
	const submitted = useRef(false);
	const [leaving, setLeaving] = useState(false);
	const leave = useRef<{
		promise: Promise<void>;
		resolve: () => void;
		reject: () => void;
		scope: "all" | "editor";
	} | null>(null);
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
	const forms = withSearchKeyForms(
		data.controls,
		changedForms(data.controls, edits),
		Object.keys(searchKeys),
	);
	const displayEdits: Record<string, Values> = {
		...edits,
		editor: { ...edits.editor, password },
	};
	for (const [provider, key] of Object.entries(searchKeys)) {
		const section = `search-provider:${provider}`;
		displayEdits[section] = { ...edits[section], api_key: key };
	}
	const publicForms = () =>
		withSearchKeyForms(
			data.controls,
			changedForms(data.controls, editSnapshot.current),
			Object.keys(privateSearch.current),
		);
	const categories = changedCategories(data.controls, forms);
	const changes = forms.reduce(
		(sum, form) =>
			sum +
			Object.keys(form.values).filter((key) => key !== "settings_revision")
				.length,
		0,
	);
	const active = data.categories.find((category) => category.id === area);
	const controls = networkControls(
		data.controls.filter((control) => control.category === area),
		edits.network?.network ??
			data.controls
				.find((control) => control.id === "network")
				?.fields.find((field) => field.key === "network")?.value,
	);
	function confirmCredentials(scope: "all" | "editor") {
		if (!leave.current) {
			let resolve!: () => void, reject!: () => void;
			const promise = new Promise<void>((yes, no) => {
				resolve = yes;
				reject = () => no(new KeepEditing());
			});
			leave.current = { promise, resolve, reject, scope };
			setLeaving(true);
		}
		return leave.current.promise;
	}
	guard.current = async () => {
		await writer.flush();
		if (
			!submitted.current &&
			(privatePassword.current || Object.keys(privateSearch.current).length)
		) {
			await confirmCredentials("all");
		}
	};

	useEffect(() => {
		mounted.current = true;
		function protectPending(event: BeforeUnloadEvent) {
			if (
				writer.pending ||
				writer.failure ||
				(!submitted.current &&
					(privatePassword.current ||
						Object.keys(privateSearch.current).length))
			) {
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
		if (section.startsWith("search-provider:") && key === "api_key") {
			const provider = section.slice("search-provider:".length);
			const next = { ...privateSearch.current };
			if (value) next[provider] = String(value);
			else delete next[provider];
			privateSearch.current = next;
			setSearchKeys(next);
			editVersion.current += 1;
			writer.queue(publicForms());
			return;
		}
		if (section === "editor" && key === "password") {
			privatePassword.current = String(value);
			setPassword(String(value));
			editVersion.current += 1;
			return;
		}
		update(section, { ...editSnapshot.current[section], [key]: value });
	}
	function update(section: string, values: Values) {
		const next = { ...editSnapshot.current, [section]: values };
		editSnapshot.current = next;
		editVersion.current += 1;
		setEdits(next);
		writer.queue(publicForms());
	}
	function editorPrivate() {
		const control = data.controls.find((control) => control.id === "editor");
		const values = {
			...Object.fromEntries(
				(control?.fields || []).map((field) => [field.key, field.value]),
			),
			...editSnapshot.current.editor,
		};
		return values.mode === "browser" &&
			values.password_action === "set" &&
			privatePassword.current
			? { password: privatePassword.current }
			: {};
	}
	function finishLeave(confirmed: boolean) {
		const current = leave.current;
		leave.current = null;
		setLeaving(false);
		if (confirmed) {
			privatePassword.current = "";
			setPassword("");
			if (current?.scope === "all") {
				privateSearch.current = {};
				setSearchKeys({});
			}
			current?.resolve();
		} else current?.reject();
	}

	async function recover(id: string) {
		const owner = ++action.current;
		setBusy(true);
		try {
			await guard.current?.();
			if (!mounted.current || owner !== action.current) return;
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
			if (reason instanceof KeepEditing) return;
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
			const sections = publicForms();
			const next = await api<Review>(
				`/api/sandboxes/${encodeURIComponent(data.name)}/preview`,
				{
					instance: data.instance,
					sections,
					...(Object.keys(privateSearch.current).length
						? { search_private: { ...privateSearch.current } }
						: {}),
					...(Object.keys(editorPrivate()).length
						? { editor_private: editorPrivate() }
						: {}),
				},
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
		let attempted = false;
		setSubmitting(true);
		try {
			if (privatePassword.current && !Object.keys(editorPrivate()).length) {
				await confirmCredentials("editor");
			}
			if (!mounted.current || owner !== action.current) return;
			attempted = true;
			const job = await api<Job>(
				`/api/sandboxes/${encodeURIComponent(data.name)}/apply`,
				{
					review: submission.review,
					invocation: submission.id,
					instance: data.instance,
					...(Object.keys(privateSearch.current).length
						? { search_private: { ...privateSearch.current } }
						: {}),
					...(Object.keys(editorPrivate()).length
						? { editor_private: editorPrivate() }
						: {}),
				},
			);
			if (mounted.current && owner === action.current) {
				submitted.current = true;
				privatePassword.current = "";
				setPassword("");
				privateSearch.current = {};
				setSearchKeys({});
				onJob(job);
			}
		} catch (reason) {
			if (reason instanceof KeepEditing) return;
			if (mounted.current && owner === action.current)
				setError(
					`${reason instanceof Error ? reason.message : String(reason)} Your draft is kept.${attempted ? " Retrying this submission checks the same invocation; it does not start another copy. You can also check Jobs." : ""}`,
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
			privatePassword.current = "";
			setPassword("");
			privateSearch.current = {};
			setSearchKeys({});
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
					? `${changes} ${changes === 1 ? "change" : "changes"} across ${categories.size} ${categories.size === 1 ? "area" : "areas"} will be reviewed together.`
					: "Changes stay in your draft until you review and apply them."}
			</p>
			{error ? (
				<div
					className="error action-error"
					role="alert"
					ref={errorRef}
					tabIndex={-1}
				>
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
								ref={area === category.id ? keepAreaVisible : undefined}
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
						{area === "primary-sign-in" && data.sign_in ? (
							<section className="settings-model-actions">
								<p>
									Connect {data.sign_in.label} to {data.name}. Sign-in details
									stay outside the workspace.
								</p>
								<div className="maintenance-buttons">
									<button type="button" onClick={() => setSigningIn(true)}>
										Sign in
									</button>
									{data.sign_in.can_copy ? (
										<button type="button" onClick={onCopySignIn}>
											Copy sign-in from this computer
										</button>
									) : null}
								</div>
								{signingIn ? (
									<TerminalDialog
										base={`/api/sandboxes/${encodeURIComponent(data.name)}`}
										instance={data.instance}
										action="primary-login"
										onClose={() => setSigningIn(false)}
									/>
								) : null}
							</section>
						) : null}
						{controls.map((control) => (
							<ControlFields
								showHeading={control.label !== active?.label}
								sandbox={{ name: data.name, instance: data.instance }}
								onScratch={onScratch}
								key={control.id}
								control={control}
								edits={displayEdits}
								onChange={change}
							/>
						))}
						{area === "skills" ? (
							<SettingsSkills
								key={draftInfo.id}
								jobs={jobs}
								submit={submitLibrary}
								values={edits["skills-source"] ?? {}}
								update={(values) => {
									if (
										mounted.current &&
										editSnapshot.current["skills-source"] ===
											edits["skills-source"]
									)
										update("skills-source", values);
								}}
							/>
						) : null}
						{onServiceSetup &&
						(["communications", "connectors"].includes(area) ||
							(area === "advisors" && hasSavedAdvisors)) ? (
							<section
								className="settings-panel"
								aria-label="Service sign-in and keys"
							>
								<h3>Service sign-in and keys</h3>
								<p>
									Set up access for this sandbox’s saved permissions. Apply
									permission changes first; your settings draft is kept when you
									open setup.
								</p>
								<div className="model-draft-row">
									{area === "communications" ? (
										<button
											type="button"
											onClick={() => onServiceSetup("slack")}
										>
											Manage Slack tokens
										</button>
									) : null}
									{area === "connectors" ? (
										<>
											{hasSavedSSH && (
												<button
													type="button"
													onClick={() => onServiceSetup("ssh")}
												>
													Manage SSH key
												</button>
											)}
											<button
												type="button"
												onClick={() => onServiceSetup("repositories")}
											>
												Manage repository tokens
											</button>
										</>
									) : null}
									{area === "advisors" ? (
										<button
											type="button"
											onClick={() => onServiceSetup("advisor")}
										>
											Manage advisor sign-ins
										</button>
									) : null}
								</div>
							</section>
						) : null}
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
							disabled={submitting || review.can_apply === false}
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
									? `${changes} ${changes === 1 ? "change" : "changes"} across ${categories.size} ${categories.size === 1 ? "area" : "areas"}`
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
								{Object.keys(searchKeys).length
									? "API keys remain only in this tab"
									: saving
										? "Saving draft…"
										: saveError
											? "Draft save needs attention"
											: draftInfo.revision
												? "Draft saved on this computer"
												: "Public edits are saved on this computer"}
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
					hasPrivatePassword={Boolean(
						password || Object.keys(searchKeys).length,
					)}
					name={data.name}
					error={discardError}
					busy={busy}
					onCancel={() => setDiscard(false)}
					onDiscard={discardDraft}
				/>
			) : null}
			{leaving ? (
				<LeavePasswords
					title={
						leave.current?.scope === "editor"
							? "Clear unused editor password?"
							: undefined
					}
					confirmLabel={
						leave.current?.scope === "editor"
							? "Clear unused password and apply"
							: undefined
					}
					description={
						leave.current?.scope === "editor"
							? "The editor password is not part of this review. Clear that unused password and apply the reviewed changes. Your reviewed Web Search keys are kept for Apply."
							: "Entered editor passwords and Web Search API keys will be cleared from this form. Your saved nonsecret settings draft is kept, and you can reenter credentials later."
					}
					onKeep={() => finishLeave(false)}
					onLeave={() => finishLeave(true)}
				/>
			) : null}
		</div>
	);
}
