import { ArrowLeft } from "lucide-react";
import { type RefObject, useEffect, useRef, useState } from "react";
import { APIError, api, newID } from "./api";
import { DraftQueue } from "./draftQueue";
import { DiscardDialog } from "./SettingsView";
import type { Draft, Job, Values } from "./types";
import { useFooterSpace } from "./useFooterSpace";

interface Connection {
	provider: string;
	endpoint?: string;
	region?: string;
	method?: string;
}
interface Metadata {
	name: string;
	instance: string;
	providers: { id: string; label: string }[];
	connections: Connection[];
	drafts: Pick<Draft, "id" | "revision" | "instance" | "updated">[];
}
interface Review {
	id: string;
	instance: string;
	title: string;
	provider: string;
	label: string;
	routing: Record<string, string>;
	previous: Record<string, string> | null;
	credential_action: string;
	saved_key_action: string;
	choice: Record<string, string>;
	confirmation: string;
	notes: string[];
}
const initial: Values = {
	provider: "openrouter",
	endpoint: "",
	region: "eu-west-1",
	method: "bearer",
	ref: "",
	label: "",
	replace: "",
};
const emptyPasswords = {
	key: "",
	access_key: "",
	secret_key: "",
	session_token: "",
};
type Passwords = typeof emptyPasswords;

export function ConnectionsView({
	name,
	guard,
	onBack,
	onJob,
}: {
	name: string;
	guard: RefObject<(() => Promise<void>) | null>;
	onBack: () => void;
	onJob: (job: Job) => void;
}) {
	const base = `/api/sandboxes/${encodeURIComponent(name)}/connections`;
	const [data, setData] = useState<Metadata | null>(null);
	const [values, setValues] = useState<Values>(initial),
		snapshot = useRef<Values>(initial);
	const [passwords, setPasswords] = useState<Passwords>(emptyPasswords),
		privateValues = useRef<Passwords>(emptyPasswords);
	const [identity, setIdentity] = useState({ id: newID(), revision: 0 });
	const generation = useRef("");
	const [saving, setSaving] = useState(false),
		[saveError, setSaveError] = useState("");
	const [error, setError] = useState(""),
		[busy, setBusy] = useState(false);
	const [keys, setKeys] = useState<{ ref: string; label: string }[]>([]),
		[keyError, setKeyError] = useState("");
	const [reusableKey, setReusableKey] = useState<boolean | null>(null);
	const [review, setReview] = useState<Review | null>(null),
		[confirmation, setConfirmation] = useState("");
	const [discard, setDiscard] = useState<Pick<
		Draft,
		"id" | "revision" | "instance" | "updated"
	> | null>(null);
	const [leaving, setLeaving] = useState(false);
	const leave = useRef<{
		promise: Promise<void>;
		resolve: () => void;
		reject: () => void;
	} | null>(null);
	const live = useRef(true),
		submitted = useRef(false),
		admissionPending = useRef(false),
		invocation = useRef(newID());
	const catalogueTail = useRef<Promise<void>>(Promise.resolve());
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
											...value.drafts.filter((row) => row.id !== saved.id),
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
	guard.current = async () => {
		await writer.flush();
		if (
			!submitted.current &&
			Object.values(privateValues.current).some(Boolean)
		) {
			if (!leave.current) {
				let resolve!: () => void, reject!: () => void;
				const promise = new Promise<void>((yes, no) => {
					resolve = yes;
					reject = () =>
						no(new Error("Your entered credentials remain in this form."));
				});
				leave.current = { promise, resolve, reject };
				setLeaving(true);
			}
			await leave.current.promise;
		}
	};
	useEffect(() => {
		live.current = true;
		let active = true;
		void api<Metadata>(base)
			.then((value) => {
				if (!active) return;
				generation.current = value.instance;
				setData(value);
			})
			.catch((reason) => {
				if (active) setError(String(reason));
			});
		function protect(event: BeforeUnloadEvent) {
			if (
				writer.pending ||
				writer.failure ||
				admissionPending.current ||
				Object.values(privateValues.current).some(Boolean)
			) {
				event.preventDefault();
				event.returnValue = "";
			}
		}
		window.addEventListener("beforeunload", protect);
		return () => {
			active = false;
			live.current = false;
			window.removeEventListener("beforeunload", protect);
		};
	}, [base, writer]);
	const provider = String(values.provider),
		endpoint = String(values.endpoint),
		region = String(values.region),
		method = String(values.method);
	const currentInstance = data?.instance || "";
	useEffect(() => {
		if (!currentInstance) return;
		let active = true;
		setKeys([]);
		setKeyError("");
		setReusableKey(null);
		const before = catalogueTail.current;
		catalogueTail.current = (async () => {
			await before;
			if (!active) return;
			try {
				const result = await api<{
					keys: { ref: string; label: string }[];
					reusable: boolean;
				}>(`${base}/keys`, {
					instance: currentInstance,
					values: { provider, endpoint, region, method },
				});
				if (active) {
					setKeys(result.keys);
					setReusableKey(result.reusable);
				}
			} catch (reason) {
				if (active) setKeyError(String(reason));
			}
		})();
		return () => {
			active = false;
		};
	}, [base, currentInstance, provider, endpoint, region, method]);
	function change(next: Values) {
		snapshot.current = next;
		setValues(next);
		writer.queue([{ section: "connection", values: next }]);
	}
	function password(field: keyof Passwords, value: string) {
		const next = { ...privateValues.current, [field]: value };
		privateValues.current = next;
		setPasswords(next);
	}
	function finishLeave(confirmed: boolean) {
		const current = leave.current;
		leave.current = null;
		setLeaving(false);
		if (confirmed) {
			privateValues.current = emptyPasswords;
			setPasswords(emptyPasswords);
			current?.resolve();
		} else current?.reject();
	}
	async function resume(id: string, asNew = false) {
		setBusy(true);
		setError("");
		try {
			await writer.flush();
			const saved = await api<Draft>(`/api/drafts/${id}`);
			if (!live.current) return;
			if (
				saved.name !== `@connections:${name}` ||
				(saved.instance !== generation.current && !asNew) ||
				saved.sections.length !== 1 ||
				saved.sections[0].section !== "connection"
			)
				throw new Error(
					"This draft belongs to another connection form or sandbox instance. Its contents are kept.",
				);
			writer.adopt(
				asNew
					? { id: newID(), revision: 0 }
					: { id: saved.id, revision: saved.revision },
			);
			snapshot.current = { ...initial, ...saved.sections[0].values };
			setValues(snapshot.current);
			if (asNew)
				writer.queue([{ section: "connection", values: snapshot.current }]);
		} catch (reason) {
			if (live.current) setError(String(reason));
		} finally {
			if (live.current) setBusy(false);
		}
	}
	async function edit(connection: Connection) {
		setBusy(true);
		setError("");
		try {
			await writer.flush();
			if (!live.current) return;
			writer.adopt({ id: newID(), revision: 0 });
			change({ ...initial, ...connection });
		} catch (reason) {
			if (live.current) setError(String(reason));
		} finally {
			if (live.current) setBusy(false);
		}
	}
	async function preview(action: "save" | "remove") {
		setBusy(true);
		setError("");
		try {
			await catalogueTail.current;
			if (!writer.identity.revision)
				writer.queue([{ section: "connection", values: snapshot.current }]);
			await writer.flush();
			const result = await api<Review>(`${base}/review`, {
				instance: generation.current,
				draft: writer.identity.id,
				revision: writer.identity.revision,
				action,
				credentials: activePasswords(action === "remove"),
			});
			if (!live.current) return;
			setReview(result);
			setConfirmation("");
			submitted.current = false;
			invocation.current = newID();
		} catch (reason) {
			if (live.current) setError(String(reason));
		} finally {
			if (live.current) setBusy(false);
		}
	}
	async function apply() {
		if (!review) return;
		setBusy(true);
		setError("");
		admissionPending.current = true;
		try {
			const result = await api<Job>(`${base}/apply`, {
				review: review.id,
				instance: review.instance,
				invocation: invocation.current,
				confirmation,
				credentials: activePasswords(Boolean(review.confirmation)),
			});
			submitted.current = true;
			admissionPending.current = false;
			if (live.current) onJob(result);
		} catch (reason) {
			const refused =
				reason instanceof APIError && reason.admission === "not-admitted";
			if (refused) admissionPending.current = false;
			if (live.current)
				setError(
					refused
						? `${reason} Your draft and entered credentials are kept. Go back to editing and review the current connection.`
						: `Check this same operation before submitting another review. ${reason}`,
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
			if (discard.id === writer.identity.id) await writer.flush();
			await api(`/api/drafts/${discard.id}/discard`, {
				revision:
					discard.id === writer.identity.id
						? writer.identity.revision
						: discard.revision,
			});
			if (!live.current) return;
			if (discard.id === writer.identity.id) {
				writer.adopt({ id: newID(), revision: 0 });
				snapshot.current = initial;
				setValues(initial);
			}
			setData((value) =>
				value
					? {
							...value,
							drafts: value.drafts.filter((row) => row.id !== discard.id),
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
	const iam = provider === "amazon-bedrock" && method === "iam";
	function activePasswords(removing = false): Passwords {
		if (removing || (!iam && snapshot.current.ref)) return emptyPasswords;
		return iam
			? { ...privateValues.current, key: "" }
			: { ...emptyPasswords, key: privateValues.current.key };
	}
	return (
		<div className="settings-page connections-detail">
			<button
				type="button"
				className="breadcrumb"
				disabled={busy}
				onClick={onBack}
			>
				<ArrowLeft size={20} /> Sandboxes
			</button>
			<h1>
				{review
					? review.confirmation
						? "Review removal"
						: "Review connection"
					: "Model connections"}
			</h1>
			<p className="subtitle">
				{name} · Credentials use the existing private inference companion.
			</p>
			{error ? (
				<p role="alert" className="error">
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
						<h2>Connection</h2>
						<dl className="creation-summary">
							<div>
								<dt>Provider</dt>
								<dd>{review.label}</dd>
							</div>
							<div>
								<dt>Current settings</dt>
								<dd>
									<Routing values={review.previous} />
								</dd>
							</div>
							<div>
								<dt>Reviewed settings</dt>
								<dd>
									<Routing values={review.routing} />
								</dd>
							</div>
							<div>
								<dt>Credentials</dt>
								<dd>{review.credential_action}</dd>
							</div>
							{review.saved_key_action ? (
								<div>
									<dt>Saved key</dt>
									<dd>{review.saved_key_action}</dd>
								</div>
							) : null}
						</dl>
					</section>
					<section className="form-section">
						<h2>What this changes</h2>
						{review.notes.map((note) => (
							<p key={note}>{note}</p>
						))}
					</section>
					{review.confirmation ? (
						<section className="form-section">
							<label htmlFor="connection-confirmation">
								Type {review.confirmation} to remove its connection and current
								credential
							</label>
							<input
								id="connection-confirmation"
								value={confirmation}
								onChange={(event) => setConfirmation(event.target.value)}
								disabled={busy}
							/>
						</section>
					) : null}
				</>
			) : (
				<>
					{data?.drafts.length ? (
						<details className="saved-drafts">
							<summary>Saved connection drafts</summary>
							{data.drafts.map((draft) => (
								<p key={draft.id} className="model-draft-row">
									<button
										type="button"
										disabled={busy}
										onClick={() =>
											void resume(
												draft.id,
												draft.instance !== generation.current,
											)
										}
									>
										{draft.instance === generation.current
											? "Resume draft"
											: "Recover as new draft"}{" "}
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
					{data?.connections.length ? (
						<section className="form-section">
							<h2>Configured connections</h2>
							{data.connections.map((row) => (
								<p key={row.provider}>
									<button
										type="button"
										disabled={busy}
										onClick={() => void edit(row)}
									>
										Edit{" "}
										{data.providers.find((item) => item.id === row.provider)
											?.label || row.provider}
									</button>
								</p>
							))}
						</section>
					) : null}
					<fieldset disabled={busy || !data} className="connection-fields">
						<section className="form-section">
							<h2>Provider</h2>
							<div className="field">
								<label htmlFor="connection-provider">Model provider</label>
								<select
									id="connection-provider"
									value={provider}
									onChange={(event) =>
										change({
											...snapshot.current,
											provider: event.target.value,
										})
									}
								>
									{data?.providers.map((row) => (
										<option value={row.id} key={row.id}>
											{row.label}
										</option>
									))}
								</select>
							</div>
							{provider === "azure" || endpoint ? (
								<div className="field">
									<label htmlFor="connection-endpoint">
										Azure / Foundry endpoint
									</label>
									<input
										id="connection-endpoint"
										value={endpoint}
										onChange={(event) =>
											change({
												...snapshot.current,
												endpoint: event.target.value,
											})
										}
									/>
									<p className="field-help">
										Use the HTTPS inference endpoint without credentials or a
										query string. An incomplete endpoint stays in this tab until
										it is valid and saved.
									</p>
								</div>
							) : null}
							{provider === "amazon-bedrock" ? (
								<>
									<div className="field">
										<label htmlFor="connection-region">AWS region</label>
										<input
											id="connection-region"
											value={region}
											onChange={(event) =>
												change({
													...snapshot.current,
													region: event.target.value,
												})
											}
										/>
									</div>
									<div className="field">
										<label htmlFor="connection-method">
											AWS authentication
										</label>
										<select
											id="connection-method"
											value={method}
											onChange={(event) =>
												change({
													...snapshot.current,
													method: event.target.value,
												})
											}
										>
											<option value="bearer">Bedrock bearer token</option>
											<option value="iam">AWS access keys</option>
										</select>
									</div>
								</>
							) : null}
						</section>
						<section className="form-section">
							<h2>Credentials</h2>
							<p className="field-help">
								Password fields stay in this form and are never saved in drafts.
								Leave them empty to keep an assigned credential when the
								connection is unchanged.
							</p>
							{Object.values(passwords).some(Boolean) ? (
								<div className="notice">
									<p>
										Entered credentials remain in this form, including fields
										for another authentication method. Only the selected
										credential source is used.
									</p>
									<button
										type="button"
										onClick={() => {
											privateValues.current = emptyPasswords;
											setPasswords(emptyPasswords);
										}}
									>
										Clear entered API key and AWS credentials
									</button>
								</div>
							) : null}
							{keyError ? (
								<p role="alert" className="error">
									{keyError}
								</p>
							) : null}
							{reusableKey === false && !iam ? (
								<p className="field-help">
									This authentication method uses a sandbox-only key. Saving a
									reusable key on this computer is not supported.
								</p>
							) : null}
							{iam ? (
								(
									[
										["access_key", "AWS access key ID"],
										["secret_key", "AWS secret access key"],
										["session_token", "AWS session token · optional"],
									] as const
								).map(([field, label]) => (
									<div className="field" key={field}>
										<label htmlFor={`connection-${field}`}>{label}</label>
										<input
											id={`connection-${field}`}
											type="password"
											autoComplete="off"
											value={passwords[field]}
											onChange={(event) => password(field, event.target.value)}
										/>
									</div>
								))
							) : (
								<>
									<div className="field">
										<label htmlFor="connection-key-ref">API key source</label>
										<select
											id="connection-key-ref"
											value={String(values.ref)}
											onChange={(event) =>
												change({ ...snapshot.current, ref: event.target.value })
											}
										>
											<option value="">
												Enter a key or keep the assigned key
											</option>
											{keys.map((row) => (
												<option value={row.ref} key={row.ref}>
													{row.label}
												</option>
											))}
											{values.ref &&
											!keys.some((row) => row.ref === values.ref) ? (
												<option value={String(values.ref)}>
													Saved choice unavailable for this endpoint
												</option>
											) : null}
										</select>
									</div>
									<div className="field">
										<label htmlFor="connection-api-key">
											API key or bearer token
										</label>
										<input
											id="connection-api-key"
											type="password"
											autoComplete="off"
											value={passwords.key}
											onChange={(event) => password("key", event.target.value)}
										/>
									</div>
									<div className="field">
										<label htmlFor="connection-key-label">
											Save entered key on this computer as · optional
										</label>
										<input
											id="connection-key-label"
											disabled={reusableKey !== true}
											value={String(values.label)}
											onChange={(event) =>
												change({
													...snapshot.current,
													label: event.target.value,
												})
											}
										/>
										<p className="field-help">
											A name saves the entered key in the system credential
											store for reuse with this provider and endpoint. Leave
											empty to use it only in this sandbox.
										</p>
									</div>
									<div className="field">
										<label htmlFor="connection-key-replace">
											Replace a saved key · optional
										</label>
										<select
											id="connection-key-replace"
											disabled={reusableKey !== true}
											value={String(values.replace)}
											onChange={(event) =>
												change({
													...snapshot.current,
													replace: event.target.value,
												})
											}
										>
											<option value="">Save as a separate key</option>
											{keys.map((row) => (
												<option value={row.ref} key={row.ref}>
													{row.label}
												</option>
											))}
											{values.replace &&
											!keys.some((row) => row.ref === values.replace) ? (
												<option value={String(values.replace)}>
													Saved replacement unavailable for this endpoint
												</option>
											) : null}
										</select>
										<p className="field-help">
											Other sandbox connections keep their currently assigned
											credentials.
										</p>
									</div>
								</>
							)}
						</section>
					</fieldset>
				</>
			)}
			<footer ref={footer} className="draft-footer lifecycle-actions">
				<span>
					{saving
						? "Saving connection draft…"
						: identity.revision
							? "Connection draft saved"
							: "Password fields are not saved in drafts"}
				</span>
				{review ? (
					<>
						<button
							type="button"
							disabled={busy || admissionPending.current}
							onClick={() => setReview(null)}
						>
							Back to editing
						</button>
						<button
							type="button"
							className={review.confirmation ? "danger" : "primary"}
							disabled={busy || confirmation !== review.confirmation}
							onClick={() => void apply()}
						>
							{busy
								? "Submitting…"
								: admissionPending.current
									? "Retry submission"
									: review.confirmation
										? "Remove connection"
										: "Save connection"}
						</button>
					</>
				) : (
					<>
						<button type="button" disabled={busy} onClick={onBack}>
							Back
						</button>
						{data?.connections.some((row) => row.provider === provider) ? (
							<button
								type="button"
								disabled={busy}
								onClick={() => void preview("remove")}
							>
								Review removal
							</button>
						) : null}
						<button
							type="button"
							className="primary"
							disabled={busy || !data}
							onClick={() => void preview("save")}
						>
							{busy ? "Preparing review…" : "Review connection"}
						</button>
					</>
				)}
			</footer>
			{discard ? (
				<DiscardDialog
					name={name}
					kind="connection"
					busy={busy}
					error={error}
					onCancel={() => setDiscard(null)}
					onDiscard={() => void discardDraft()}
				/>
			) : null}
			{leaving ? (
				<LeavePasswords
					onKeep={() => finishLeave(false)}
					onLeave={() => finishLeave(true)}
				/>
			) : null}
		</div>
	);
}

function Routing({ values }: { values: Record<string, string> | null }) {
	if (!values) return "Not connected";
	if (!Object.keys(values).length) return "Provider’s standard endpoint";
	const labels: Record<string, string> = {
		endpoint: "Endpoint",
		region: "AWS region",
		method: "Authentication",
	};
	return Object.entries(values).map(([key, value]) => (
		<p key={key}>
			{labels[key] || key}:{" "}
			{key === "method"
				? value === "iam"
					? "AWS access keys"
					: "Bedrock bearer token"
				: value}
		</p>
	));
}

function LeavePasswords({
	onKeep,
	onLeave,
}: {
	onKeep: () => void;
	onLeave: () => void;
}) {
	const dialog = useRef<HTMLDialogElement>(null);
	useEffect(() => {
		const current = dialog.current,
			previous = document.activeElement;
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
			aria-labelledby="leave-passwords-title"
			onCancel={(event) => {
				event.preventDefault();
				onKeep();
			}}
		>
			<h2 id="leave-passwords-title">Leave entered credentials behind?</h2>
			<p>
				Your API key or AWS password fields will be cleared from this form. Your
				saved connection draft is kept, and you can reenter credentials later.
			</p>
			<div className="modal-actions">
				<button type="button" onClick={onKeep}>
					Keep editing
				</button>
				<button type="button" onClick={onLeave}>
					Leave without passwords
				</button>
			</div>
		</dialog>
	);
}
