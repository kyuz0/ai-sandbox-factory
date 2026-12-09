import { Check, Info, LoaderCircle, RefreshCw } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { EditorLink } from "./EditorLink";
import type { Job } from "./types";

function CancelCreation({ job }: { job: Job }) {
	const [pending, setPending] = useState(false);
	const [acknowledgement, setAcknowledgement] = useState<Job | null>(null);
	const [error, setError] = useState("");
	const live = useRef(true);
	useEffect(() => {
		live.current = true;
		return () => {
			live.current = false;
		};
	}, []);
	async function cancel() {
		setPending(true);
		setError("");
		try {
			const result = await api<Job>(`/api/jobs/${job.id}/cancel`, {});
			if (live.current) setAcknowledgement(result);
		} catch (reason) {
			if (live.current) setError(String(reason));
		} finally {
			if (live.current) setPending(false);
		}
	}
	return (
		<div className="creation-cancel">
			{acknowledgement &&
			!["admitted", "running"].includes(acknowledgement.status) ? (
				<p role="status">
					Creation has finished ({acknowledgement.status}). Its saved result
					will appear here.
				</p>
			) : (job.cancel_status || acknowledgement?.cancel_status) ===
				"too_late" ? (
				<p role="status">
					Creation is finishing. Its completed result will appear here.
				</p>
			) : (job.cancel_status || acknowledgement?.cancel_status) ===
				"accepted" ? (
				<p role="status">
					Cancellation accepted. Waiting for the creation worker and its cleanup
					to finish.
				</p>
			) : acknowledgement?.cancel_requested || job.cancel_requested ? (
				<p role="status">
					Cancellation requested. Waiting for the worker to acknowledge it.
				</p>
			) : (
				<button type="button" disabled={pending} onClick={() => void cancel()}>
					{pending ? "Requesting cancellation…" : "Cancel creation"}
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

export function JobsView({
	onRequest,
	onSkillDiscovery,
}: {
	onRequest: (name: string, id: string) => void;
	onSkillDiscovery: (id: string) => void;
}) {
	const [jobs, setJobs] = useState<Job[]>([]);
	const [error, setError] = useState("");
	const [loading, setLoading] = useState(true);
	const [revision, setRevision] = useState(0);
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
			<p className="quiet">
				Jobs continue when you close the browser. Completed results stay on this
				computer.
			</p>
			<button
				type="button"
				disabled={loading}
				onClick={() => setRevision((value) => value + 1)}
			>
				<RefreshCw size={20} /> Refresh jobs
			</button>
			{error ? (
				<p role="alert" className="error">
					{error}
				</p>
			) : null}
			{loading ? (
				<p role="status">
					<LoaderCircle className="spin" size={22} /> Reading jobs…
				</p>
			) : null}
			{!loading && !jobs.length ? (
				<div className="empty-section">
					<Check size={28} />
					<h2>No web jobs yet</h2>
					<p>
						New web operations and their results will appear here. Work started
						in other terminals stays with its owner.
					</p>
				</div>
			) : null}
			{jobs.map((job) => (
				<article className="form-section" key={job.id} data-job-id={job.id}>
					<h2>{job.title}</h2>
					<p>
						{job.name} · <strong>{job.status}</strong> ·{" "}
						{new Date(job.created * 1000).toLocaleString()}
					</p>
					{job.status === "succeeded" ? (
						<p>{job.completion || "All reviewed changes completed."}</p>
					) : null}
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
					{job.kind === "creation" &&
					(job.status === "admitted" || job.status === "running") ? (
						<CancelCreation job={job} />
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
					{job.error ? (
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
									<span>{step.status}</span>
									{step.error ? <p className="error">{step.error}</p> : null}
								</li>
							))}
						</ol>
					) : null}
					<details className="explanation">
						<summary>Job reference</summary>
						<code>{job.id}</code>
					</details>
				</article>
			))}
		</section>
	);
}
