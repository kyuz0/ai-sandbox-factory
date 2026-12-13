import { ArrowLeft } from "lucide-react";
import { type RefObject, useEffect, useRef, useState } from "react";
import { APIError, api, newID } from "./api";
import { DraftQueue } from "./draftQueue";
import { KeepEditing, LeavePasswords } from "./LeavePasswords";
import { DiscardDialog } from "./SettingsView";
import type { Draft, Job, Values } from "./types";
import { useActionError } from "./useActionError";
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
	providers: { id: string; label: string; endpoint?: string }[];
	connections: Connection[];
	workstation_keys?: {
		ref: string;
		label: string;
		provider: string;
		endpoint: string;
		auth?: string;
	}[];
	workstation_error?: string;
	drafts: Pick<Draft, "id" | "revision" | "instance" | "updated">[];
}
interface Review {
	id: string;
	instance: string;
	title: string;
	action?: string;
	provider: string;
	label: string;
	routing: Record<string, string>;
	previous: Record<string, string> | null;
	credential_action: string;
	saved_key_action: string;
	choice: Record<string, string>;
	confirmation: string;
	notes: string[];
	assignment?: {
		configured: boolean;
		assignment?: { label?: string } | null;
	} | null;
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
function hasPasswords(entries: Record<string, Passwords>) {
	return Object.values(entries).some((entry) =>
		Object.values(entry).some(Boolean),
	);
}
const initialKeys: Values = {
	provider: "",
	ref: "",
	label: "",
	replace: "",
	refresh: "yes",
};

export function ConnectionsView({
	name,
	expectedInstance,
	guard,
	onBack,
	onJob,
	mode = "hosted",
	onOther,
}: {
	name: string;
	expectedInstance?: string;
	guard: RefObject<(() => Promise<void>) | null>;
	onBack: () => void;
	onJob: (job: Job) => void;
	mode?: "hosted" | "keys";
	onOther?: () => void;
}) {
	const managed = mode === "keys";
	const defaults = managed ? initialKeys : initial;
	const namespace = `${managed ? "@provider-keys:" : "@connections:"}${name}`;
	const base = `/api/sandboxes/${encodeURIComponent(name)}/${managed ? "provider-keys" : "connections"}`;
	const [data, setData] = useState<Metadata | null>(null);
	const [values, setValues] = useState<Values>(defaults),
		snapshot = useRef<Values>(defaults);
	const [editing, setEditing] = useState(false);
	const [focusField, setFocusField] = useState<"provider" | "endpoint" | null>(
		null,
	);
	const endpointInput = useRef<HTMLInputElement>(null);
	const providerSelect = useRef<HTMLSelectElement>(null);
	const [passwordEntries, setPasswordEntries] = useState<
		Record<string, Passwords>
	>({});
	const privateValues = useRef(passwordEntries);
	const [identity, setIdentity] = useState({ id: newID(), revision: 0 });
	const generation = useRef("");
	const [saving, setSaving] = useState(false),
		[saveError, setSaveError] = useState("");
	const [error, setError, errorRef] = useActionError<HTMLParagraphElement>();
	const [busy, setBusy] = useState(false);
	const [keys, setKeys] = useState<{ ref: string; label: string }[]>([]),
		[keyError, setKeyError] = useState("");
	const [reusableKey, setReusableKey] = useState<boolean | null>(null);
	const [keyRevision, setKeyRevision] = useState(0);
	const keyRefresh = useRef(keyRevision);
	const [review, setReview] = useState<Review | null>(null),
		[confirmation, setConfirmation] = useState("");
	const [discard, setDiscard] = useState<Pick<
		Draft,
		"id" | "revision" | "instance" | "updated"
	> | null>(null);
	const [leaving, setLeaving] = useState(false);
	const [forgetJob, setForgetJob] = useState<Job | null>(null);
	const [forgetReadError, setForgetReadError] = useState("");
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
	const footer = useFooterSpace(editing || Boolean(review), true);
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
		if (!submitted.current && hasPasswords(privateValues.current)) {
			if (!leave.current) {
				let resolve!: () => void, reject!: () => void;
				const promise = new Promise<void>((yes, no) => {
					resolve = yes;
					reject = () => no(new KeepEditing());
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
				if (expectedInstance && value.instance !== expectedInstance)
					throw new Error(
						"This sandbox was replaced. Open its current connections from Sandboxes; the previous setup is kept.",
					);
				if (!active) return;
				generation.current = value.instance;
				setData(value);
				if (
					managed &&
					!snapshot.current.provider &&
					!writer.identity.revision
				) {
					snapshot.current = {
						...snapshot.current,
						provider: value.providers[0]?.id || "",
					};
					setValues(snapshot.current);
				}
			})
			.catch((reason) => {
				if (active) setError(String(reason));
			});
		function protect(event: BeforeUnloadEvent) {
			if (
				writer.pending ||
				writer.failure ||
				admissionPending.current ||
				hasPasswords(privateValues.current)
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
	}, [base, writer, managed, expectedInstance, setError]);
	const forgetID = forgetJob?.id;
	useEffect(() => {
		if (!forgetID) return;
		let active = true;
		let timer: ReturnType<typeof setTimeout>;
		async function poll() {
			try {
				const job = await api<Job>(`/api/jobs/${forgetID}`);
				if (!active) return;
				setForgetJob(job);
				if (
					["succeeded", "failed", "uncertain", "cancelled"].includes(job.status)
				) {
					const current = await api<Metadata>(base);
					if (active && current.instance === generation.current) {
						setData(current);
						setKeyRevision((value) => value + 1);
						setForgetReadError("");
					}
				} else timer = setTimeout(() => void poll(), 1000);
			} catch (reason) {
				if (active) {
					setForgetReadError(
						reason instanceof APIError && reason.busy
							? `Saved-key refresh is waiting: ${reason}. Your job is kept; Factory will read its status again.`
							: `Cannot refresh saved-key state: ${reason}. Check the recorded result in Jobs.`,
					);
					if (reason instanceof APIError && reason.busy)
						timer = setTimeout(() => void poll(), 1000);
				}
			}
		}
		void poll();
		return () => {
			active = false;
			clearTimeout(timer);
		};
	}, [base, forgetID]);
	const provider = String(values.provider),
		endpoint = String(values.endpoint),
		region = String(values.region),
		method = String(values.method);
	const currentInstance = data?.instance || "";
	const recipient = JSON.stringify([
		identity.id,
		provider,
		managed
			? data?.providers.find((row) => row.id === provider)?.endpoint
			: provider === "azure"
				? endpoint
				: provider === "amazon-bedrock"
					? region
					: "",
	]);
	const passwords = passwordEntries[recipient] || emptyPasswords;
	useEffect(() => {
		if (!focusField || !editing || busy || review) return;
		const input =
			focusField === "endpoint"
				? endpointInput.current
				: providerSelect.current;
		if (input) {
			input.focus();
			setFocusField(null);
		}
	}, [focusField, editing, busy, review]);
	function showEditor(field: "provider" | "endpoint" = "provider") {
		setEditing(true);
		setFocusField(field);
	}
	useEffect(() => {
		if (!editing || !currentInstance || !provider) return;
		keyRefresh.current = keyRevision;
		const revision = keyRevision;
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
					values: managed
						? { provider }
						: { provider, endpoint, region, method },
				});
				if (active && keyRefresh.current === revision) {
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
	}, [
		base,
		editing,
		currentInstance,
		provider,
		endpoint,
		region,
		method,
		managed,
		keyRevision,
	]);
	function change(next: Values) {
		snapshot.current = next;
		setValues(next);
		writer.queue([{ section: "connection", values: next }]);
	}
	function password(field: keyof Passwords, value: string) {
		const next = {
			...privateValues.current,
			[recipient]: {
				...(privateValues.current[recipient] || emptyPasswords),
				[field]: value,
			},
		};
		privateValues.current = next;
		setPasswordEntries(next);
	}
	function finishLeave(confirmed: boolean) {
		const current = leave.current;
		leave.current = null;
		setLeaving(false);
		if (confirmed) {
			privateValues.current = {};
			setPasswordEntries({});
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
				saved.name !== namespace ||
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
			snapshot.current = { ...defaults, ...saved.sections[0].values };
			setValues(snapshot.current);
			showEditor();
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
			showEditor();
		} catch (reason) {
			if (live.current) setError(String(reason));
		} finally {
			if (live.current) setBusy(false);
		}
	}
	async function forget(ref: string) {
		setBusy(true);
		setError("");
		try {
			await writer.flush();
			const result = await api<Review>(`${base}/forget-review`, {
				instance: generation.current,
				ref,
			});
			if (live.current) {
				setReview(result);
				setConfirmation("");
				invocation.current = newID();
			}
		} catch (reason) {
			if (live.current) setError(String(reason));
		} finally {
			if (live.current) setBusy(false);
		}
	}
	async function preview(
		action: "save" | "remove" | "assign" | "disconnect" | "remember",
	) {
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
				credentials: activePasswords(
					action === "remove" || action === "disconnect",
				),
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
			submitted.current = review.action !== "forget";
			admissionPending.current = false;
			if (live.current) {
				if (review.action === "forget") {
					setForgetJob(result);
					setReview(null);
				} else onJob(result);
			}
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
				snapshot.current = defaults;
				setValues(defaults);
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
	const iam = !managed && provider === "amazon-bedrock" && method === "iam";
	function activePasswords(removing = false): Passwords {
		if (removing || (!iam && snapshot.current.ref)) return emptyPasswords;
		return iam
			? { ...passwords, key: "" }
			: { ...emptyPasswords, key: passwords.key };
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
					? managed
						? review.action === "forget" || review.action === "remember"
							? "Review saved key"
							: review.action === "disconnect"
								? "Review disconnection"
								: "Review key assignment"
						: review.confirmation
							? "Review removal"
							: "Review connection"
					: managed
						? "Provider keys"
						: "Model connections"}
			</h1>
			<p className="subtitle">
				{name} · Credentials stay outside the sandbox workspace.
			</p>
			{onOther && !review ? (
				<section className="form-section">
					<button type="button" disabled={busy} onClick={onOther}>
						{managed ? "Hosted connections" : "Local, plugin and saved keys"}
					</button>
				</section>
			) : null}
			{forgetJob ? (
				<section className="form-section" role="status">
					<h2>Saved-key operation</h2>
					<p>
						{forgetJob.title}: {forgetJob.status}
					</p>
					{forgetJob.error ? <p className="error">{forgetJob.error}</p> : null}
					{forgetReadError ? (
						<p role="alert" className="error">
							{forgetReadError}
						</p>
					) : null}
					<p>
						Your provider form and password entry are kept. The result is also
						available in Jobs.
					</p>
				</section>
			) : null}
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
					{!managed && !review && provider !== "azure" && endpoint && (
						<button
							type="button"
							disabled={busy}
							onClick={() => {
								setError("");
								change({ ...snapshot.current, provider: "azure" });
								showEditor("endpoint");
							}}
						>
							Edit Azure endpoint
						</button>
					)}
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
							{review.action === "forget"
								? "Saved workstation key"
								: managed
									? "Provider key"
									: "Connection"}
						</h2>
						<dl className="creation-summary">
							<div>
								<dt>{review.action === "forget" ? "Key name" : "Provider"}</dt>
								<dd>{review.label}</dd>
							</div>
							{managed ? (
								<>
									{review.action === "forget" ? (
										<div>
											<dt>Provider</dt>
											<dd>{review.provider}</dd>
										</div>
									) : null}
									<div>
										<dt>Endpoint</dt>
										<dd>{review.routing.endpoint}</dd>
									</div>
									{review.routing.auth ? (
										<div>
											<dt>Authentication</dt>
											<dd>{review.routing.auth}</dd>
										</div>
									) : null}
									{review.assignment ? (
										<div>
											<dt>Current key</dt>
											<dd>
												{review.assignment.configured
													? review.assignment.assignment?.label ||
														"Entered API key"
													: "No key assigned"}
											</dd>
										</div>
									) : null}
								</>
							) : (
								<>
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
								</>
							)}
							<div>
								<dt>Credentials</dt>
								<dd>{review.credential_action}</dd>
							</div>
							{review.saved_key_action && review.action !== "forget" ? (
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
							<div className="field">
								<label htmlFor="connection-confirmation">
									Type {review.confirmation}{" "}
									{review.action === "forget"
										? "to forget this saved workstation key"
										: managed
											? "to disconnect this sandbox’s assigned key"
											: "to remove its connection and current credential"}
								</label>
								<input
									id="connection-confirmation"
									value={confirmation}
									onChange={(event) => setConfirmation(event.target.value)}
									disabled={busy}
								/>
							</div>
						</section>
					) : null}
				</>
			) : (
				<>
					{managed ? (
						<section className="form-section">
							<h2>Saved keys on this computer</h2>
							{data?.workstation_error ? (
								<p role="alert" className="error">
									{data.workstation_error} You can still assign a newly entered
									key without saving it on this computer.
								</p>
							) : null}
							<p className="field-help">
								Forgetting a saved key keeps the copies already assigned to
								sandboxes.
							</p>
							{data?.workstation_keys?.length ? (
								data.workstation_keys.map((row) => (
									<div className="saved-key-row" key={row.ref}>
										<div>
											<strong>{row.label}</strong>
											<p>
												{row.provider} · {row.endpoint}
												{row.auth ? ` · ${row.auth}` : ""}
											</p>
										</div>
										<button
											type="button"
											disabled={busy}
											onClick={() => void forget(row.ref)}
										>
											Forget {row.label}…
										</button>
									</div>
								))
							) : (
								<p>No workstation keys are saved.</p>
							)}
						</section>
					) : null}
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
					{data && (
						<div className="form-section">
							{!managed && !data.connections.length && (
								<p>No hosted providers connected.</p>
							)}
							{managed && !data.providers.length && !editing ? (
								<p>
									Configure a local server or provider plugin in Model Providers
									to assign a key.
								</p>
							) : (
								<button
									type="button"
									disabled={busy}
									aria-expanded={editing}
									onClick={() => (editing ? setEditing(false) : showEditor())}
								>
									{editing
										? "Hide setup"
										: managed
											? "Assign key…"
											: "Connect hosted provider…"}
								</button>
							)}
						</div>
					)}
					{editing && (
						<fieldset disabled={busy || !data} className="connection-fields">
							<section className="form-section">
								<h2>Provider</h2>
								<div className="field">
									<label htmlFor="connection-provider">Model provider</label>
									<select
										id="connection-provider"
										ref={providerSelect}
										value={provider}
										onChange={(event) =>
											change({
												...snapshot.current,
												provider: event.target.value,
											})
										}
									>
										{managed && !data?.providers.length ? (
											<option value="">
												No local/plugin provider configured
											</option>
										) : null}
										{data?.providers.map((row) => (
											<option value={row.id} key={row.id}>
												{row.label}
											</option>
										))}
									</select>
								</div>
								{managed ? (
									<p className="field-help">
										{data?.providers.find((row) => row.id === provider)
											?.endpoint ||
											"Configure a local server or provider plugin in Model Providers first."}
									</p>
								) : null}
								{!managed && provider === "azure" ? (
									<div className="field">
										<label htmlFor="connection-endpoint">
											Azure / Foundry endpoint
										</label>
										<input
											id="connection-endpoint"
											ref={endpointInput}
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
											query string. An incomplete endpoint stays in this tab
											until it is valid and saved.
										</p>
									</div>
								) : null}
								{!managed && provider === "amazon-bedrock" ? (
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
									Password fields stay in this form and are never saved in
									drafts.{" "}
									{managed
										? "Choose an endpoint-matched saved key or enter a new API key."
										: "Leave them empty to keep an assigned credential when the connection is unchanged."}
								</p>
								{managed ? (
									<div className="field">
										<label className="check-choice">
											<input
												type="checkbox"
												checked={values.refresh !== "no"}
												onChange={(event) =>
													change({
														...snapshot.current,
														refresh: event.target.checked ? "yes" : "no",
													})
												}
											/>
											<span>
												Refresh the catalogue when connecting this provider’s
												first key
											</span>
										</label>
									</div>
								) : null}
								{hasPasswords(passwordEntries) ? (
									<div className="notice">
										<p>
											Entered credentials stay with their provider and endpoint
											in this tab. Only the selected authentication method is
											used.
										</p>
										<button
											type="button"
											onClick={() => {
												privateValues.current = {};
												setPasswordEntries({});
											}}
										>
											{managed
												? "Clear entered API key"
												: "Clear entered API key and AWS credentials"}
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
												onChange={(event) =>
													password(field, event.target.value)
												}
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
													change({
														...snapshot.current,
														ref: event.target.value,
													})
												}
											>
												<option value="">
													{managed
														? "Enter a new API key"
														: "Enter a key or keep the assigned key"}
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
												onChange={(event) =>
													password("key", event.target.value)
												}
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
					)}
				</>
			)}
			{(editing || review) && (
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
											? review.action === "forget"
												? "Forget saved key"
												: managed
													? "Disconnect key"
													: "Remove connection"
											: managed
												? review.action === "remember"
													? "Save workstation key"
													: "Assign key"
												: "Save connection"}
							</button>
						</>
					) : (
						<>
							<button type="button" disabled={busy} onClick={onBack}>
								Back
							</button>
							{managed ? (
								<button
									type="button"
									disabled={busy || !provider || !values.label || !!values.ref}
									onClick={() => void preview("remember")}
								>
									Review save on this computer
								</button>
							) : null}
							{managed ||
							data?.connections.some((row) => row.provider === provider) ? (
								<button
									type="button"
									disabled={busy || !provider}
									onClick={() =>
										void preview(managed ? "disconnect" : "remove")
									}
								>
									{managed ? "Review disconnection" : "Review removal"}
								</button>
							) : null}
							<button
								type="button"
								className="primary"
								disabled={busy || !data || (managed && !provider)}
								onClick={() => void preview(managed ? "assign" : "save")}
							>
								{busy
									? "Preparing review…"
									: managed
										? "Review assignment"
										: "Review connection"}
							</button>
						</>
					)}
				</footer>
			)}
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
