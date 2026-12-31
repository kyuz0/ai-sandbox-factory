import {
	Ban,
	CircleCheck,
	CircleHelp,
	CircleX,
	Clock,
	Info,
	LoaderCircle,
	RefreshCw,
	TriangleAlert,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import {
	CreationFollowups,
	type CreationSetupTarget,
} from "./CreationFollowups";
import { EditorLink } from "./EditorLink";
import type { Job } from "./types";

import "./JobsView.css";

const statuses = {
	admitted: { label: "Queued", icon: Clock },
	running: { label: "Running", icon: LoaderCircle },
	succeeded: { label: "Completed", icon: CircleCheck },
	failed: { label: "Failed", icon: CircleX },
	uncertain: { label: "Failed", icon: TriangleAlert },
	cancelled: { label: "Cancelled", icon: Ban },
};
function statusInfo(status: string) {
	return Object.hasOwn(statuses, status)
		? statuses[status as keyof typeof statuses]
		: { label: "Unknown", icon: CircleHelp };
}
export function JobStatus({ status }: { status: string }) {
	const { label, icon: Icon } = statusInfo(status);
	return (
		<span
			className="job-status"
			data-status={status}
			title={status === "uncertain" ? "Check what changed" : undefined}
		>
			<Icon
				aria-hidden="true"
				size={16}
				className={status === "running" ? "spin" : undefined}
			/>
			{label}
		</span>
	);
}
function updated(job: Job) {
	return new Date((job.updated ?? job.created) * 1000).toLocaleString();
}
type Cancellation = {
	pending?: boolean;
	acknowledgement?: Job;
	error?: string;
};
function CancelCreation({
	job,
	cancellation,
	cancel,
}: {
	job: Job;
	cancellation?: Cancellation;
	cancel: () => void;
}) {
	const { pending, acknowledgement, error } = cancellation || {};
	const packages = !!job.package_install;
	return (
		<div className="creation-cancel">
			{acknowledgement &&
			!["admitted", "running"].includes(acknowledgement.status) ? (
				<p role="status">
					{job.kind === "container-batch"
						? "Container update"
						: packages
							? "Package installation"
							: "Creation"}{" "}
					has finished ({statusInfo(acknowledgement.status).label}). Its saved
					result will appear here.
				</p>
			) : (job.cancel_status || acknowledgement?.cancel_status) ===
				"too_late" ? (
				<p role="status">
					{packages
						? "APT has started. Its result will appear here."
						: "Creation is finishing. Its completed result will appear here."}
				</p>
			) : (job.cancel_status || acknowledgement?.cancel_status) ===
				"accepted" ? (
				<p role="status">
					{packages
						? "Cancellation accepted. APT will not start."
						: "Cancellation accepted. Waiting for the creation worker and its cleanup to finish."}
				</p>
			) : acknowledgement?.cancel_requested || job.cancel_requested ? (
				<p role="status">
					Cancellation requested. Waiting for the worker to acknowledge it.
				</p>
			) : (
				<button type="button" disabled={pending} onClick={cancel}>
					{pending
						? "Requesting cancellation…"
						: job.kind === "container-batch"
							? "Cancel remaining updates"
							: packages
								? "Cancel package installation"
								: "Cancel creation"}
				</button>
			)}
			{error ? (
				<p role="alert" className="error">
					{error}
				</p>
			) : null}
		</div>
	);
}

type JobActions = {
	onReviewContainers?: () => void;
	onCreationSetup: (target: CreationSetupTarget) => void;
	onRequest: (name: string, id: string) => void;
	onSavedActivity: (name: string) => void;
	onSkillDiscovery: (id: string) => void;
};

function TransferResult({
	result,
}: {
	result: NonNullable<Job["transfer_result"]>;
}) {
	return (
		<section aria-label="Transfer result">
			<h3>Transfer result</h3>
			<dl>
				<div>
					<dt>Host path</dt>
					<dd>{result.path}</dd>
				</div>
				{result.sha256 && (
					<div>
						<dt>SHA-256</dt>
						<dd>
							<code>{result.sha256}</code>
						</dd>
					</div>
				)}
				{result.count !== undefined && (
					<div>
						<dt>Exported conversations</dt>
						<dd>{result.count ?? "Count unavailable"}</dd>
					</div>
				)}
				{result.added !== undefined && (
					<div>
						<dt>Added conversations</dt>
						<dd>{result.added}</dd>
					</div>
				)}
				{result.skipped !== undefined && (
					<div>
						<dt>Skipped conversations</dt>
						<dd>{result.skipped}</dd>
					</div>
				)}
			</dl>
			{result.notices?.map((notice) => (
				<p className="notice" key={notice}>
					{notice}
				</p>
			))}
		</section>
	);
}

function JobDetails({
	cancellation,
	cancel,
	job,
	stale,
	close,
	onRequest,
	onSavedActivity,
	onSkillDiscovery,
	onReviewContainers,
	onCreationSetup,
}: JobActions & {
	job: Job;
	stale: boolean;
	close: () => void;
	cancellation?: Cancellation;
	cancel: () => void;
}) {
	const dialog = useRef<HTMLDialogElement>(null);
	const failedStep = job.steps?.find((step) => step.status === "failed");
	const trace =
		job.status === "failed" &&
		job.error &&
		/\n\s*(at |File "|Traceback )/.test(job.error);
	const unreadableProvider =
		trace &&
		job.error?.includes("EACCES") &&
		job.error.includes("/opt/sandbox/provider-runner.mjs");
	useEffect(() => {
		const current = dialog.current;
		if (current && !current.open) current.showModal();
		return () => current?.close();
	}, []);
	return (
		<dialog
			ref={dialog}
			className="modal collection-details job-detail"
			aria-labelledby="job-detail-title"
			data-job-details={job.id}
			onCancel={(event) => {
				event.preventDefault();
				close();
			}}
		>
			<header className="modal-heading">
				<h2 id="job-detail-title">{job.title}</h2>
				<button type="button" onClick={close}>
					Close details
				</button>
			</header>
			<div className="modal-body">
				<p className="job-detail-meta">
					<JobStatus status={job.status} /> <span>{job.name || "—"}</span>{" "}
					<span>Updated {updated(job)}</span>
				</p>
				{stale && (
					<p role="status">
						This job is no longer in the current list. Its last known details
						are shown.
					</p>
				)}
				<fieldset
					className="job-detail-body"
					aria-label="Job result and actions"
					disabled={stale}
				>
					{job.status === "uncertain" && (
						<p>The job stopped. Some changes may already have been made.</p>
					)}
					{job.status === "succeeded" ? (
						<p>{job.completion || "All reviewed changes completed."}</p>
					) : null}
					{job.status === "succeeded" &&
						Boolean(job.creation_followups?.length) && (
							<CreationFollowups
								job={job}
								stale={stale}
								onSetup={(target) => {
									close();
									onCreationSetup(target);
								}}
							/>
						)}
					{job.status === "succeeded" && job.transfer_result && (
						<TransferResult result={job.transfer_result} />
					)}
					{job.preserve_activity &&
						!["running", "admitted"].includes(job.status) && (
							<button
								type="button"
								onClick={() => {
									close();
									onSavedActivity(job.name);
								}}
							>
								{job.status === "succeeded"
									? "View saved activity"
									: "Check saved activity"}
							</button>
						)}
					{job.status === "succeeded" && job.editor_ready ? (
						<EditorLink job={job.id} />
					) : null}
					{job.skill_discovery ? (
						<button
							type="button"
							onClick={() => onSkillDiscovery(job.skill_discovery || "")}
						>
							View found skills
						</button>
					) : null}
					{job.skill_discovery_error ? (
						<p className="error">{job.skill_discovery_error}</p>
					) : null}
					{job.status === "admitted" || job.status === "running" ? (
						<p role="status">
							<LoaderCircle className="spin" size={18} />{" "}
							{job.status === "admitted"
								? job.decision === "reject"
									? "Waiting for the request receiver to acknowledge rejection…"
									: "Starting the admitted worker…"
								: "The worker is carrying out this reviewed operation…"}
						</p>
					) : null}
					{job.kind === "container-batch" &&
					onReviewContainers &&
					!["running", "admitted"].includes(job.status) ? (
						<button type="button" onClick={onReviewContainers}>
							Review remaining
						</button>
					) : null}
					{job.kind === "request" ? (
						<p className="notice">
							Agent notification:{" "}
							{job.delivery === "delivered"
								? "delivered"
								: job.delivery === "unknown" || job.delivery === "unconfirmed"
									? "not confirmed; refresh the request status"
									: "awaiting delivery after completion"}
							.
						</p>
					) : null}
					{job.progress && job.status === "running" ? (
						<p role="status">{job.progress.label}</p>
					) : null}
					{(job.kind === "creation" ||
						job.kind === "container-batch" ||
						job.package_install) &&
					(job.status === "admitted" || job.status === "running") ? (
						<CancelCreation
							job={job}
							cancellation={cancellation}
							cancel={cancel}
						/>
					) : null}
					{job.delivery_error ? (
						<p className="error">{job.delivery_error}</p>
					) : null}
					{job.request_id ? (
						<button
							type="button"
							onClick={() => onRequest(job.name, job.request_id || "")}
						>
							View request
						</button>
					) : null}
					{trace ? (
						<>
							<p className="error">
								<Info size={20} />
								{unreadableProvider
									? "The editor can’t read the sandbox’s model provider files. Check for a sandbox update before trying again."
									: `“${failedStep?.label || job.title}” failed. Check the error details before trying again.`}
							</p>
							<details className="explanation">
								<summary>Error details</summary>
								<pre className="worker-diagnostic">{job.error}</pre>
							</details>
						</>
					) : job.error ? (
						<p className="error">
							<Info size={20} />
							{job.error}
						</p>
					) : null}
					{job.dispatch_warning ? (
						<p className="notice">{job.dispatch_warning}</p>
					) : null}
					{job.recording_error ? (
						<p className="notice">{job.recording_error}</p>
					) : null}
					{job.output ? (
						<details className="explanation">
							<summary>Worker diagnostic</summary>
							<pre className="worker-diagnostic">{job.output}</pre>
						</details>
					) : null}
					{job.steps?.length ? (
						<ol className="job-steps">
							{job.steps.map((step) => (
								<li key={step.id}>
									<strong>{step.label}</strong>
									<JobStatus
										status={
											step.status === "completed"
												? "succeeded"
												: step.status === "pending"
													? "admitted"
													: step.status
										}
									/>
									{step.error ? <p className="error">{step.error}</p> : null}
								</li>
							))}
						</ol>
					) : null}
					<details className="explanation">
						<summary>Job reference</summary>
						<code>{job.id}</code>
					</details>
				</fieldset>
			</div>
		</dialog>
	);
}

export function JobsView({
	onRequest,
	onSavedActivity,
	onSkillDiscovery,
	onReviewContainers,
	onCreationSetup,
}: JobActions) {
	const [jobs, setJobs] = useState<Job[]>([]);
	const [error, setError] = useState("");
	const [loading, setLoading] = useState(true);
	const [revision, setRevision] = useState(0);
	const [query, setQuery] = useState("");
	const [filter, setFilter] = useState("");
	const [page, setPage] = useState(0);
	const [cancellations, setCancellations] = useState<
		Record<string, Cancellation>
	>({});
	async function cancelJob(job: Job) {
		const id = job.id;
		setCancellations((current) => ({ ...current, [id]: { pending: true } }));
		try {
			const acknowledgement = await api<Job>(
				`/api/jobs/${id}/${job.kind === "container-batch" ? "cancel-containers" : job.package_install ? "cancel-packages" : "cancel"}`,
				{},
			);
			setCancellations((current) => ({
				...current,
				[id]: { acknowledgement },
			}));
		} catch (reason) {
			setCancellations((current) => ({
				...current,
				[id]: { error: String(reason) },
			}));
		}
	}
	const [selectedId, setSelectedId] = useState<string | null>(null);
	const previous = useRef<Job | null>(null);
	const trigger = useRef<HTMLButtonElement | null>(null);
	const search = useRef<HTMLInputElement | null>(null);
	const selected = jobs.find((job) => job.id === selectedId);
	useEffect(() => {
		if (selected) previous.current = selected;
	}, [selected]);
	useEffect(() => {
		if (!selectedId && trigger.current) {
			(trigger.current.isConnected ? trigger.current : search.current)?.focus({
				preventScroll: true,
			});
			trigger.current = null;
		}
	}, [selectedId]);
	const key = query.trim().toLocaleLowerCase();
	const matches = jobs.filter(
		(job) =>
			(!filter || job.status === filter) &&
			[job.title, job.name, job.id].some((value) =>
				value?.toLocaleLowerCase().includes(key),
			),
	);
	const pages = Math.max(1, Math.ceil(matches.length / 25));
	const current = Math.min(page, pages - 1);
	useEffect(() => {
		setPage((value) => Math.min(value, pages - 1));
	}, [pages]);
	const details = selected || previous.current;
	useEffect(() => {
		if (revision > 0) setLoading(true);
		let active = true;
		let timer: ReturnType<typeof setTimeout>;
		async function load() {
			try {
				const result = await api<{ jobs: Job[] }>("/api/jobs");
				if (!active) return;
				setJobs(result.jobs);
				setError("");
			} catch (reason) {
				if (active)
					setError(reason instanceof Error ? reason.message : String(reason));
			} finally {
				if (active) {
					setLoading(false);
					timer = setTimeout(load, 2000);
				}
			}
		}
		void load();
		return () => {
			active = false;
			clearTimeout(timer);
		};
	}, [revision]);
	return (
		<section className="jobs-list" aria-label="Saved jobs">
			<div className="collection-tools job-tools">
				<label>
					<span>Search jobs</span>
					<input
						ref={search}
						type="search"
						value={query}
						placeholder="Operation, sandbox or reference…"
						onChange={(event) => {
							setQuery(event.target.value);
							setPage(0);
						}}
					/>
				</label>
				<label>
					<span id="job-status-filter-label">Status</span>
					<select
						aria-labelledby="job-status-filter-label"
						value={filter}
						onChange={(event) => {
							setFilter(event.target.value);
							setPage(0);
						}}
					>
						<option value="">All statuses</option>
						{Object.entries(statuses).map(([value, info]) => (
							<option key={value} value={value}>
								{value === "uncertain" ? "Failed (check changes)" : info.label}
							</option>
						))}
					</select>
				</label>
				<button
					type="button"
					disabled={loading}
					onClick={() => setRevision((value) => value + 1)}
				>
					<RefreshCw size={16} aria-hidden="true" />
					Refresh jobs
				</button>
			</div>
			{error && (
				<p role="alert" className="error">
					{error}
				</p>
			)}
			{loading && (
				<p role="status">
					<LoaderCircle className="spin" size={16} /> Reading jobs…
				</p>
			)}
			{jobs.length > 0 ? (
				<>
					<p className="job-count" role="status">
						{matches.length ? current * 25 + 1 : 0}
						{matches.length
							? `–${Math.min((current + 1) * 25, matches.length)}`
							: ""}{" "}
						of {matches.length}{" "}
						{filter || key ? `matching jobs (${jobs.length} total)` : "jobs"}
					</p>
					{matches.length ? (
						<div className="table-wrap collection-table jobs-table">
							<table aria-label="Jobs">
								<thead>
									<tr>
										<th scope="col">Operation</th>
										<th scope="col" className="job-sandbox">
											Sandbox
										</th>
										<th scope="col">Status</th>
										<th scope="col" className="job-updated">
											Updated
										</th>
										<th scope="col">Details</th>
									</tr>
								</thead>
								<tbody>
									{matches
										.slice(current * 25, (current + 1) * 25)
										.map((job) => (
											<tr key={job.id} data-job-id={job.id}>
												<th scope="row">
													<span className="job-title" title={job.title}>
														{job.title}
													</span>
												</th>
												<td className="job-sandbox">{job.name || "—"}</td>
												<td>
													<JobStatus status={job.status} />
												</td>
												<td className="job-updated">{updated(job)}</td>
												<td>
													<button
														type="button"
														onClick={(event) => {
															trigger.current = event.currentTarget;
															previous.current = job;
															setSelectedId(job.id);
														}}
														aria-haspopup="dialog"
													>
														View details
													</button>
												</td>
											</tr>
										))}
								</tbody>
							</table>
						</div>
					) : (
						<p>No matching jobs. Change your search or status filter.</p>
					)}
					{pages > 1 && (
						<nav className="collection-pages" aria-label="Jobs pages">
							<button
								type="button"
								disabled={current === 0}
								onClick={() => setPage(current - 1)}
							>
								Previous page
							</button>
							<span>
								Page {current + 1} of {pages}
							</span>
							<button
								type="button"
								disabled={current === pages - 1}
								onClick={() => setPage(current + 1)}
							>
								Next page
							</button>
						</nav>
					)}
				</>
			) : (
				!loading &&
				!error && (
					<div className="empty-section">
						<h2>No web jobs yet</h2>
						<p>
							New web operations and their results will appear here. Work
							started in other terminals stays with its owner.
						</p>
					</div>
				)
			)}
			{selectedId && details && (
				<JobDetails
					key={selectedId}
					job={details}
					stale={!selected}
					cancellation={cancellations[selectedId]}
					cancel={() => void cancelJob(details)}
					onRequest={onRequest}
					onSavedActivity={onSavedActivity}
					onSkillDiscovery={onSkillDiscovery}
					onReviewContainers={onReviewContainers}
					onCreationSetup={onCreationSetup}
					close={() => setSelectedId(null)}
				/>
			)}
		</section>
	);
}
