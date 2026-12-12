import {
	type RefObject,
	useCallback,
	useEffect,
	useMemo,
	useRef,
	useState,
} from "react";
import {
	APIError,
	api,
	clearServiceSubmission,
	newID,
	readServiceSubmission,
	type ServiceSubmission,
	saveServiceSubmission,
} from "./api";
import { DraftQueue, type DraftStatus } from "./draftQueue";
import { KeepEditing, LeavePasswords } from "./LeavePasswords";
import { DiscardDialog } from "./SettingsView";
import { Tabs } from "./Tabs";
import { useFooterSpace } from "./useFooterSpace";
import "./ServiceSetupView.css";
import type { Draft, Job } from "./types";

export type ServiceTab = "slack" | "repositories" | "ssh" | "advisor";
type Action =
	| "slack-set"
	| "slack-remove"
	| "repository-set"
	| "repository-forget"
	| "ssh-generate"
	| "advisor-copy";
type Intent = { action: Action; target: string };
type Selection = Intent & { tab: ServiceTab };
type Project = { url: string; forge: string };
type Saved = Project & { saved_at: string; revision: string | null };
type Header = Pick<Draft, "id" | "instance" | "revision" | "updated">;
interface Metadata {
	name: string;
	instance: string;
	slack: boolean;
	ssh: boolean;
	repositories: Record<string, Project>;
	advisors: string[];
	slack_labels: Record<string, string>;
	forge_labels: Record<string, string>;
	advisor_labels: Record<string, string>;
	action_labels: Record<Action, string>;
	drafts: Header[];
}
type Status = { name: string; instance: string } & (
	| { service: "slack"; slots: Record<string, boolean> | null }
	| { service: "repositories"; tokens: Record<string, Saved> }
	| {
			service: "ssh";
			state: "loaded" | "locked" | "missing" | "unavailable";
			public_key?: string;
	  }
	| {
			service: "advisor";
			target: string;
			present: boolean | null;
			description: string;
	  }
);
type Request = { instance: string; service: ServiceTab; target?: string };
type Handoff = { command: string; status_request: Request };
type Review = Intent & {
	id: string;
	instance: string;
	title: string;
	destination: string;
	summary: string;
};
const tabs: Record<ServiceTab, string> = {
	slack: "Slack",
	repositories: "Repository tokens",
	ssh: "SSH public key",
	advisor: "Advisor sign-in",
};
const actions: Record<ServiceTab, Action[]> = {
	slack: ["slack-set", "slack-remove"],
	repositories: ["repository-set", "repository-forget"],
	ssh: ["ssh-generate"],
	advisor: ["advisor-copy"],
};
function first(tab: ServiceTab): Selection {
	return {
		tab,
		action: actions[tab][0],
		target: tab === "slack" ? "botToken" : tab === "ssh" ? "ssh" : "",
	};
}
function fromDraft(draft: Draft, name: string, instance: string): Selection {
	const form = draft.sections[0];
	const value = form?.values;
	const tab = (Object.keys(actions) as ServiceTab[]).find((id) =>
		actions[id].includes(value?.action as Action),
	);
	if (
		draft.name !== "@service-keys:" + name ||
		draft.instance !== instance ||
		draft.sections.length !== 1 ||
		form?.section !== "service-key" ||
		!tab ||
		typeof value?.target !== "string"
	)
		throw new Error(
			"This draft belongs to another service setup or sandbox instance. Its saved contents are kept.",
		);
	return { tab, action: value.action as Action, target: value.target };
}
function summarize(status: Status | null, selected: Selection) {
	if (!status) return "";
	switch (status.service) {
		case "slack":
			return status.slots === null
				? "Token status unavailable. Start the Pi sandbox and refresh."
				: status.slots[selected.target]
					? "A token is saved."
					: "No token is saved.";
		case "repositories":
			return selected.target
				? status.tokens[selected.target]
					? `Token saved ${new Date(status.tokens[selected.target].saved_at).toLocaleString()}.`
					: "No token is saved for this project."
				: `${Object.keys(status.tokens).length} saved project tokens.`;
		case "ssh":
			return {
				missing: "No SSH key is configured.",
				locked: "The saved SSH key is locked.",
				loaded: "An SSH key is loaded.",
				unavailable: "SSH key status is unavailable.",
			}[status.state];
		case "advisor":
			return (
				(status.present === null
					? "Credential presence unavailable."
					: status.present
						? "A credential is present."
						: "No credential is present.") +
				" " +
				status.description
			);
	}
}
export function ServiceSetupView({
	name,
	instance,
	initialTab,
	guard,
	onBack,
	onJob,
}: {
	name: string;
	instance: string;
	initialTab: ServiceTab;
	guard: RefObject<(() => Promise<void>) | null>;
	onBack: () => void;
	onJob: (job: Job) => void;
}) {
	const base = `/api/sandboxes/${encodeURIComponent(name)}/service-setup`;
	const [data, setData] = useState<Metadata | null>(null);
	const footer = useFooterSpace();
	const [selected, setSelected] = useState(() => first(initialTab));
	const [token, setToken] = useState(""),
		privateToken = useRef("");
	const [status, setStatus] = useState<Status | null>(null),
		[statusError, setStatusError] = useState(""),
		[reading, setReading] = useState(false);
	const [review, setReview] = useState<Review | null>(null),
		[handoff, setHandoff] = useState<Handoff | null>(null);
	const [error, setError] = useState(""),
		[busy, setBusy] = useState(""),
		[job, setJob] = useState<Job | null>(null);
	const [receipt, setReceipt] = useState<ServiceSubmission | null>(null),
		[storageError, setStorageError] = useState("");
	const [discard, setDiscard] = useState(false),
		[leave, setLeave] = useState<{
			resolve: () => void;
			reject: () => void;
		} | null>(null);
	const [draft, setDraft] = useState<DraftStatus | null>(null);
	const live = useRef(true),
		epoch = useRef(0),
		readSequence = useRef(0),
		transitionSequence = useRef(0),
		admission = useRef(false);
	const foreground = useRef(""),
		invocation = useRef(""),
		activeReceipt = useRef<ServiceSubmission | null>(null);
	const initialID = useRef("");
	if (!initialID.current) initialID.current = newID();
	const writer = useMemo(
		() =>
			new DraftQueue<Intent>(
				{ id: initialID.current, revision: 0 },
				async (identity, values) => {
					const saved = await api<Draft>(`${base}/draft`, {
						...identity,
						instance,
						values,
					});
					if (live.current)
						setData(
							(current) =>
								current && {
									...current,
									drafts: [
										{
											id: saved.id,
											instance: saved.instance,
											revision: saved.revision,
											updated: saved.updated,
										},
										...current.drafts.filter((d) => d.id !== saved.id),
									],
								},
						);
					return saved;
				},
				(state) => {
					if (live.current) setDraft(state);
				},
			),
		[base, instance],
	);
	const clearToken = useCallback(() => {
		privateToken.current = "";
		setToken("");
	}, []);
	const working = useCallback((value: string) => {
		foreground.current = value;
		setBusy(value);
	}, []);
	function invalidate() {
		epoch.current++;
		readSequence.current++;
		invocation.current = "";
		setReview(null);
		setHandoff(null);
		setError("");
		setReading(false);
		working("");
	}
	const leaveDecision = useRef<Promise<void> | null>(null);
	const confirmClearToken = useCallback(async () => {
		if (privateToken.current) {
			leaveDecision.current ??= new Promise<void>((resolve, reject) =>
				setLeave({ resolve, reject: () => reject(new KeepEditing()) }),
			).finally(() => {
				leaveDecision.current = null;
			});
			await leaveDecision.current;
		}
	}, []);
	const allowLeaving = useCallback(async () => {
		if (admission.current)
			throw new Error("Wait for the current service submission to finish.");
		await writer.flush();
		await confirmClearToken();
	}, [writer, confirmClearToken]);
	async function forkDraft() {
		const owner = epoch.current;
		try {
			await confirmClearToken();
			if (!live.current || owner !== epoch.current) return;
			invalidate();
			writer.fork(newID());
		} catch (reason) {
			if (
				!(reason instanceof KeepEditing) &&
				live.current &&
				epoch.current === owner
			)
				setError(String(reason));
		}
	}
	useEffect(() => {
		live.current = true;
		const protect = (e: BeforeUnloadEvent) => {
			if (
				privateToken.current ||
				writer.pending ||
				writer.failure ||
				admission.current
			) {
				e.preventDefault();
				e.returnValue = "";
			}
		};
		window.addEventListener("beforeunload", protect);
		guard.current = allowLeaving;
		return () => {
			live.current = false;
			epoch.current++;
			window.removeEventListener("beforeunload", protect);
			if (guard.current === allowLeaving) guard.current = null;
		};
	}, [guard, allowLeaving, writer]);
	const metadataSequence = useRef(0);
	const loadMetadata = useCallback(async () => {
		const serial = ++metadataSequence.current;
		try {
			const result = await api<Metadata>(base);
			if (!live.current || serial !== metadataSequence.current) return;
			if (result.name !== name || result.instance !== instance)
				throw new Error(
					"This sandbox was replaced. Reopen its current Settings.",
				);
			setData(result);
			setError("");
		} catch (reason) {
			if (live.current && serial === metadataSequence.current)
				setError(String(reason));
		}
	}, [base, name, instance]);
	useEffect(() => {
		void loadMetadata();
		return () => {
			metadataSequence.current++;
		};
	}, [loadMetadata]);
	useEffect(() => {
		try {
			const value = readServiceSubmission(name, instance);
			activeReceipt.current = value;
			setReceipt(value);
		} catch (reason) {
			setStorageError(String(reason));
		}
	}, [name, instance]);
	const read = useCallback(
		async (request: Request) => {
			const sequence = ++readSequence.current,
				owner = epoch.current;
			setReading(true);
			setStatusError("");
			setStatus(null);
			const current = () =>
				live.current &&
				owner === epoch.current &&
				sequence === readSequence.current;
			try {
				// The terminal job receipt can arrive while its worker or an earlier
				// status read still holds the native lifecycle lock.
				let result: Status;
				const deadline = performance.now() + 5000;
				for (;;) {
					if (!current()) return;
					try {
						result = await api<Status>(`${base}/status`, request);
						break;
					} catch (reason) {
						if (
							!(
								reason instanceof APIError &&
								reason.busy &&
								performance.now() < deadline
							)
						)
							throw reason;
						await new Promise((resolve) => setTimeout(resolve, 200));
					}
				}
				if (!current()) return;
				if (
					result.name !== name ||
					result.instance !== instance ||
					result.service !== request.service ||
					(result.service === "advisor" && result.target !== request.target)
				)
					throw new Error(
						"The reply belongs to another service. Refresh its status.",
					);
				setStatus(result);
			} catch (reason) {
				if (current()) {
					setStatus(null);
					setStatusError(String(reason));
				}
			} finally {
				if (current()) setReading(false);
			}
		},
		[base, name, instance],
	);
	const statusRequest = useMemo<Request>(
		() => ({
			instance,
			service: selected.tab,
			...(selected.tab === "advisor" ? { target: selected.target } : {}),
		}),
		[instance, selected],
	);
	const enabled =
		!!data &&
		(selected.tab === "repositories" ||
			(selected.tab === "advisor"
				? data.advisors.includes(selected.target)
				: data[selected.tab]));
	useEffect(() => {
		setStatus(null);
		setStatusError("");
		setHandoff(null);
		if (enabled) void read(statusRequest);
	}, [enabled, read, statusRequest]);
	async function change(next: Selection, saved?: Draft) {
		if (admission.current) return;
		const owner = epoch.current,
			transition = ++transitionSequence.current;
		try {
			await allowLeaving();
			if (
				!live.current ||
				owner !== epoch.current ||
				transition !== transitionSequence.current
			)
				return;
			invalidate();
			clearToken();
			setStatus(null);
			setJob(null);
			if (saved) writer.adopt({ id: saved.id, revision: saved.revision });
			else if (next.tab !== selected.tab)
				writer.adopt({ id: newID(), revision: 0 });
			else if (next.target)
				writer.queue({ action: next.action, target: next.target });
			setSelected(next);
		} catch (reason) {
			if (
				!(reason instanceof KeepEditing) &&
				live.current &&
				owner === epoch.current
			)
				setError(String(reason));
		}
	}
	function editToken(value: string) {
		invalidate();
		privateToken.current = value;
		setToken(value);
		if (writer.identity.revision === 0 && !writer.pending)
			writer.queue({ action: selected.action, target: selected.target });
	}
	async function resume(id: string) {
		if (admission.current) return;
		const owner = ++epoch.current;
		working("resume");
		setReview(null);
		invocation.current = "";
		try {
			const saved = await api<Draft>(`/api/drafts/${id}`);
			if (!live.current || owner !== epoch.current) return;
			const next = fromDraft(saved, name, instance);
			await change(next, saved);
		} catch (reason) {
			if (live.current && owner === epoch.current) setError(String(reason));
		} finally {
			if (live.current && owner === epoch.current) working("");
		}
	}
	async function prepare() {
		if (
			!selected.target ||
			foreground.current ||
			activeReceipt.current ||
			storageError
		)
			return;
		const owner = ++epoch.current;
		working("review");
		setError("");
		setReview(null);
		try {
			if (writer.identity.revision === 0 && !writer.pending)
				writer.queue({ action: selected.action, target: selected.target });
			await writer.flush();
			if (owner !== epoch.current || !live.current) return;
			const { id, revision } = writer.identity;
			const result = await api<Review>(base + "/review", {
				instance,
				draft: id,
				revision,
				credentials: selected.action.endsWith("-set")
					? { token: privateToken.current }
					: {},
			});
			if (owner !== epoch.current || !live.current) return;
			if (
				result.instance !== instance ||
				result.action !== selected.action ||
				result.target !== selected.target
			)
				throw new Error(
					"The review belongs to another selection. Review the current draft again.",
				);
			invocation.current = newID();
			setReview(result);
		} catch (reason) {
			if (owner === epoch.current && live.current) setError(String(reason));
		} finally {
			if (owner === epoch.current && live.current) working("");
		}
	}
	async function submit(recover = false) {
		if (
			admission.current ||
			storageError ||
			(!recover && (!review || activeReceipt.current))
		)
			return;
		const submission = recover
			? activeReceipt.current
			: review
				? { name, instance, review: review.id, invocation: invocation.current }
				: null;
		if (!submission) return;
		admission.current = true;
		working("apply");
		setError("");
		try {
			saveServiceSubmission(submission);
			activeReceipt.current = submission;
			setReceipt(submission);
			const { review: reviewID, invocation: call } = submission;
			const result = await api<Job>(base + "/apply", {
				instance,
				review: reviewID,
				invocation: call,
				...(!recover
					? {
							credentials: selected.action.endsWith("-set")
								? { token: privateToken.current }
								: {},
						}
					: {}),
			});
			if (
				result.kind !== "service-key" ||
				result.name !== name ||
				result.id !== reviewID ||
				result.invocation !== call
			)
				throw new Error(
					"Factory did not confirm this exact service job. Check its saved submission.",
				);
			clearServiceSubmission(submission);
			activeReceipt.current = null;
			if (!live.current) return;
			setReceipt(null);
			clearToken();
			setReview(null);
			setJob(result);
		} catch (reason) {
			if (!live.current) return;
			if (reason instanceof APIError && reason.admission === "not-admitted") {
				clearServiceSubmission(submission);
				activeReceipt.current = null;
				setReceipt(null);
				setReview(null);
				invocation.current = "";
			}
			setError(String(reason));
		} finally {
			admission.current = false;
			if (live.current) working("");
		}
	}
	const jobId = job?.id;
	useEffect(() => {
		if (!jobId) return;
		let active = true;
		let timer: ReturnType<typeof setTimeout>;
		const owner = epoch.current;
		async function poll() {
			try {
				const result = await api<Job>(`/api/jobs/${jobId}`);
				if (!active || epoch.current !== owner) return;
				if (
					result.id !== jobId ||
					result.name !== name ||
					result.kind !== "service-key"
				)
					throw new Error("The job belongs to another service submission.");
				setJob(result);
				if (["admitted", "running"].includes(result.status))
					timer = setTimeout(poll, 400);
				else if (result.status === "succeeded") {
					if (
						result.steps?.some(
							(step) => "action" in step && step.action === "ssh-generate",
						)
					) {
						if (selected.tab === "ssh")
							void read({ instance, service: "ssh", target: "show" });
					} else if (enabled) void read(statusRequest);
				}
			} catch (reason) {
				if (active && epoch.current === owner) setError(String(reason));
			}
		}
		void poll();
		return () => {
			active = false;
			clearTimeout(timer);
		};
	}, [jobId, name, instance, read, statusRequest, selected.tab, enabled]);
	async function terminal() {
		const owner = ++epoch.current;
		working("handoff");
		setError("");
		setHandoff(null);
		setReview(null);
		invocation.current = "";
		try {
			const result = await api<Handoff>(base + "/handoff", {
				instance,
				action: selected.tab === "ssh" ? "ssh-unlock" : "advisor-login",
				target: selected.target,
			});
			if (live.current && owner === epoch.current) {
				if (
					result.status_request.instance !== instance ||
					result.status_request.service !== selected.tab ||
					(selected.tab === "advisor" &&
						result.status_request.target !== selected.target)
				)
					throw new Error(
						"The terminal instruction belongs to another service.",
					);
				setHandoff(result);
			}
		} catch (reason) {
			if (live.current && owner === epoch.current) setError(String(reason));
		} finally {
			if (live.current && owner === epoch.current) working("");
		}
	}
	async function removeDraft() {
		working("discard");
		setError("");
		try {
			if (writer.identity.revision)
				await api(`/api/drafts/${writer.identity.id}/discard`, {
					revision: writer.identity.revision,
				});
			const id = writer.identity.id;
			writer.discardLocal({ id: newID(), revision: 0 });
			clearToken();
			invalidate();
			setDiscard(false);
			setData(
				(current) =>
					current && {
						...current,
						drafts: current.drafts.filter((row) => row.id !== id),
					},
			);
		} catch (reason) {
			setError(String(reason));
		} finally {
			working("");
		}
	}
	const stored = status?.service === "repositories" ? status.tokens : {};
	const targets =
		selected.tab === "slack"
			? data?.slack_labels
			: selected.tab === "advisor"
				? Object.fromEntries(
						(data?.advisors ?? []).map((id) => [id, data?.advisor_labels[id]]),
					)
				: selected.tab === "repositories"
					? Object.fromEntries(
							Object.entries({ ...stored, ...data?.repositories }).map(
								([id, row]) => [
									id,
									`${data?.forge_labels[row.forge] || row.forge} · ${row.url}`,
								],
							),
						)
					: { ssh: "SSH companion" };
	const valid =
		!!selected.target &&
		!!targets?.[selected.target] &&
		enabled &&
		!!status &&
		(status.service === "slack"
			? !!status.slots &&
				(selected.action === "slack-set"
					? !!token
					: status.slots[selected.target])
			: status.service === "repositories"
				? selected.action === "repository-set"
					? !!data?.repositories[selected.target] && !!token
					: !!stored[selected.target]
				: status.service === "ssh"
					? ["missing", "unavailable"].includes(status.state)
					: true);
	const tabItems = (Object.keys(tabs) as ServiceTab[]).filter(
		(id) =>
			id === "repositories" ||
			id === initialTab ||
			(id === "advisor" ? data?.advisors.length : data?.[id]),
	);
	const shownDrafts = data?.drafts ?? [];
	const targetLabel =
		selected.tab === "slack"
			? "Slack credential"
			: selected.tab === "advisor"
				? "Enabled advisor"
				: "Git project";
	return (
		<div className="settings-page service-setup">
			<button type="button" className="breadcrumb" onClick={onBack}>
				Back to sandbox settings
			</button>
			<h1>{review ? "Review service setup" : "Service setup"}</h1>
			<p className="subtitle">{name}</p>
			{error && (
				<p className="error" role="alert">
					{error}
				</p>
			)}
			{storageError && (
				<p className="error" role="alert">
					{storageError}
				</p>
			)}
			{receipt && (
				<section
					className="settings-panel"
					aria-label="Unconfirmed service submission"
				>
					<h2>Check service submission</h2>
					<p>
						The browser has a receipt for this submission. Check whether Factory
						admitted it before applying another change.
					</p>
					<button
						type="button"
						disabled={!!busy}
						onClick={() => void submit(true)}
					>
						{busy === "apply"
							? "Checking submission…"
							: "Check exact submission"}
					</button>
				</section>
			)}
			{job && (
				<section className="settings-panel" aria-label="Service job">
					<h2>{job.title}</h2>
					<p role="status">{job.status}</p>
					{job.error && <p className="error">{job.error}</p>}
					<button type="button" onClick={() => onJob(job)}>
						View job
					</button>
				</section>
			)}
			{!data ? (
				<p role="status">
					{error ? (
						<button type="button" onClick={() => void loadMetadata()}>
							Retry service setup
						</button>
					) : (
						"Loading service setup…"
					)}
				</p>
			) : review ? (
				<section className="settings-panel">
					<h2>{review.title}</h2>
					<dl className="facts">
						<div>
							<dt>Sandbox</dt>
							<dd>{name}</dd>
						</div>
						<div>
							<dt>Credential destination</dt>
							<dd>{review.destination}</dd>
						</div>
					</dl>
					<p>{review.summary}</p>
					<div className="draft-footer lifecycle-actions" ref={footer}>
						<button
							type="button"
							disabled={!!busy}
							onClick={() => {
								setReview(null);
								invocation.current = "";
							}}
						>
							Back to editing
						</button>
						<button
							type="button"
							className="primary"
							disabled={!!busy || !!receipt || !!storageError}
							onClick={() => void submit()}
						>
							{busy === "apply" ? "Submitting…" : "Apply service setup"}
						</button>
					</div>
				</section>
			) : (
				<>
					<Tabs
						label="Private service setup"
						selected={selected.tab}
						items={tabItems.map((id) => ({ id, label: tabs[id] }))}
						onSelect={(id) => {
							if (!admission.current) void change(first(id as ServiceTab));
						}}
					>
						<div className="service-fields">
							{selected.tab !== "ssh" && (
								<label>
									<span>{targetLabel}</span>
									<select
										aria-label={targetLabel}
										value={selected.target}
										disabled={!!receipt || busy === "apply"}
										onChange={(e) => {
											const target = e.target.value;
											void change({
												...selected,
												target,
												action:
													selected.tab === "repositories" &&
													target &&
													!data.repositories[target]
														? "repository-forget"
														: selected.action,
											});
										}}
									>
										{(selected.tab !== "slack" ||
											!targets?.[selected.target]) && (
											<option value="">Choose a target</option>
										)}
										{selected.target && !targets?.[selected.target] && (
											<option aria-label={targetLabel} value={selected.target}>
												Previously selected target · unavailable
											</option>
										)}
										{Object.entries(targets ?? {}).map(([id, label]) => (
											<option key={id} value={id}>
												{label}
											</option>
										))}
									</select>
								</label>
							)}
							{actions[selected.tab].length > 1 && (
								<label>
									<span>Action</span>
									<select
										disabled={!!receipt || busy === "apply"}
										aria-label="Action"
										value={selected.action}
										onChange={(e) =>
											void change({
												...selected,
												action: e.target.value as Action,
											})
										}
									>
										{actions[selected.tab].map((action) => (
											<option key={action} value={action}>
												{data.action_labels[action]}
											</option>
										))}
									</select>
								</label>
							)}
							{selected.action.endsWith("-set") &&
								selected.target &&
								targets?.[selected.target] && (
									<label>
										<span>New token</span>
										<input
											key={`${writer.identity.id}:${selected.action}:${selected.target}`}
											type="password"
											autoComplete="new-password"
											value={token}
											disabled={!status || !!receipt || busy === "apply"}
											onChange={(e) => editToken(e.target.value)}
										/>
									</label>
								)}
						</div>
						{!enabled && (
							<p>
								{selected.tab === "advisor"
									? "Choose an advisor enabled in saved Settings."
									: selected.tab === "ssh"
										? "Apply SSH destinations in Settings before setting up a key."
										: "This service is unavailable for the saved sandbox."}
							</p>
						)}
						{selected.tab === "repositories" && (
							<p className="quiet">
								Checking saved tokens may briefly start the private repository
								companion.
							</p>
						)}
						{reading && <p role="status">Checking service status…</p>}
						{statusError && (
							<p role="alert" className="error">
								Status unavailable. {statusError}
							</p>
						)}
						{status && <p role="status">{summarize(status, selected)}</p>}
						{status?.service === "ssh" && status.public_key && (
							<label>
								<span>Public key</span>
								<textarea readOnly value={status.public_key} />
							</label>
						)}
						<div className="model-draft-row">
							<button
								type="button"
								disabled={!enabled || reading || !!busy}
								onClick={() => void read(statusRequest)}
							>
								Refresh status
							</button>
							{selected.tab === "ssh" && data.ssh && (
								<button
									type="button"
									disabled={reading || !!busy}
									onClick={() =>
										void read({ instance, service: "ssh", target: "show" })
									}
								>
									Show public key
								</button>
							)}
							{enabled &&
								(selected.tab === "advisor" ||
									(selected.tab === "ssh" &&
										status?.service === "ssh" &&
										status.state === "locked")) && (
									<button
										type="button"
										disabled={!!busy}
										onClick={() => void terminal()}
									>
										{selected.tab === "ssh"
											? "Unlock in terminal"
											: "Sign in in terminal"}
									</button>
								)}
						</div>
						{handoff && (
							<section className="settings-panel">
								<h3>Host terminal</h3>
								<pre className="worker-diagnostic">{handoff.command}</pre>
								<button
									type="button"
									disabled={reading || !!busy}
									onClick={() => void read(handoff.status_request)}
								>
									Check status after returning
								</button>
							</section>
						)}
					</Tabs>
					{shownDrafts.length > 0 && (
						<details className="saved-drafts">
							<summary>Saved service drafts ({shownDrafts.length})</summary>
							{shownDrafts.map((saved) => (
								<div key={saved.id} data-draft-id={saved.id}>
									<span>
										{new Date(saved.updated * 1000).toLocaleString()}
										{saved.instance !== instance ? " · previous sandbox" : ""}
									</span>
									<button
										type="button"
										disabled={
											saved.instance !== instance ||
											busy === "apply" ||
											!!receipt
										}
										onClick={() => void resume(saved.id)}
									>
										Resume service draft
									</button>
								</div>
							))}
						</details>
					)}
					{draft?.error && (
						<p className="error" role="alert">
							{draft.error}{" "}
							<button type="button" onClick={() => writer.retry()}>
								Retry saving draft
							</button>
							<button type="button" onClick={() => void forkDraft()}>
								Save as new draft
							</button>
						</p>
					)}
					<footer className="draft-footer lifecycle-actions" ref={footer}>
						<button
							type="button"
							disabled={
								!!busy ||
								!!receipt ||
								!(writer.identity.revision || writer.failure)
							}
							onClick={() => setDiscard(true)}
						>
							Discard service draft
						</button>
						{draft?.saving && <span role="status">Saving draft…</span>}
						<button
							type="button"
							className="primary"
							disabled={
								!valid ||
								!!busy ||
								!!receipt ||
								!!storageError ||
								!!draft?.error
							}
							onClick={() => void prepare()}
						>
							{busy === "review" ? "Preparing review…" : "Review service setup"}
						</button>
					</footer>
				</>
			)}
			{leave && (
				<LeavePasswords
					description="Leaving clears the token entered for this draft and destination. Your saved service draft is kept."
					confirmLabel="Leave and clear token"
					onKeep={() => {
						setLeave(null);
						leave.reject();
					}}
					onLeave={() => {
						clearToken();
						setLeave(null);
						leave.resolve();
					}}
				/>
			)}
			{discard && (
				<DiscardDialog
					name={name}
					kind="service setup"
					localOnly={!writer.identity.revision}
					busy={busy === "discard"}
					error={error}
					hasPrivatePassword={!!token}
					onCancel={() => setDiscard(false)}
					onDiscard={() => void removeDraft()}
				/>
			)}
		</div>
	);
}
