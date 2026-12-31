import { ArrowLeft, LoaderCircle, RefreshCw } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api, newID } from "./api";
import type { Job, RequestReview, RequestStatus } from "./types";
import { useActionError } from "./useActionError";

export function RequestView({
	name,
	requestId,
	onBack,
	onJob,
	onSettings,
}: {
	name: string;
	requestId: string;
	onBack: () => void;
	onJob: (job: Job) => void;
	onSettings: () => void;
}) {
	const [status, setStatus] = useState<RequestStatus | null>(null);
	const [review, setReview] = useState<RequestReview | null>(null);
	const [error, setError] = useState("");
	const [decisionError, setDecisionError, errorRef] =
		useActionError<HTMLParagraphElement>();
	const [busy, setBusy] = useState(false);
	const [refresh, setRefresh] = useState(0);
	const mounted = useRef(true);
	const back = useRef<HTMLButtonElement>(null);
	useEffect(() => back.current?.focus(), []);
	const decision = useRef<{
		review: string;
		choice: string;
		id: string;
	} | null>(null);
	const [unconfirmed, setUnconfirmed] = useState("");
	useEffect(() => {
		mounted.current = true;
		if (refresh > 0) {
			setReview(null);
			setError("");
			setDecisionError("");
			back.current?.focus();
		}
		let active = true;
		let timer: ReturnType<typeof setTimeout>;
		let initial = true;
		async function load() {
			try {
				const current = await api<RequestStatus>(
					`/api/sandboxes/${encodeURIComponent(name)}/requests/${requestId}`,
				);
				if (!active) return;
				setStatus(current);
				if (initial && current.state === "pending") {
					const prepared = await api<RequestReview>(
						`/api/sandboxes/${encodeURIComponent(name)}/request-review`,
						{ id: requestId },
					);
					if (!active) return;
					setReview(prepared);
					decision.current = null;
					setUnconfirmed("");
				}
				initial = false;
				setError("");
			} catch (reason) {
				if (active)
					setError(reason instanceof Error ? reason.message : String(reason));
			} finally {
				if (active && !initial) timer = setTimeout(load, 2000);
			}
		}
		void load();
		return () => {
			active = false;
			mounted.current = false;
			clearTimeout(timer);
		};
	}, [name, requestId, refresh, setDecisionError]);
	async function decide(choice: "approve" | "reject") {
		if (!review || busy) return;
		if (
			!decision.current ||
			decision.current.review !== review.id ||
			decision.current.choice !== choice
		) {
			decision.current = { review: review.id, choice, id: newID() };
		}
		const submission = decision.current;
		setBusy(true);
		setDecisionError("");
		setUnconfirmed(choice);
		try {
			const job = await api<Job>(
				`/api/sandboxes/${encodeURIComponent(name)}/request-decision`,
				{
					review: submission.review,
					invocation: submission.id,
					instance: review.instance,
					decision: choice,
				},
			);
			if (mounted.current) onJob(job);
		} catch (reason) {
			if (mounted.current)
				setDecisionError(
					`${reason instanceof Error ? reason.message : String(reason)} Your decision has not been confirmed in this view. Check Jobs or retry the same submission.`,
				);
		} finally {
			if (mounted.current) setBusy(false);
		}
	}
	const pending = status?.state === "pending";
	useEffect(() => {
		if (!pending && document.activeElement === document.body) {
			back.current?.focus();
		}
	}, [pending]);
	if (!status || (pending && !review)) {
		return (
			<div className="request-detail">
				<h1>Settings request</h1>
				<div className="review-actions" key="actions">
					<button type="button" ref={back} onClick={onBack}>
						<ArrowLeft size={18} />
						Back
					</button>
					{error && (
						<button
							type="button"
							onClick={() => setRefresh((value) => value + 1)}
						>
							Retry
						</button>
					)}
				</div>
				{error ? (
					<p className="error" role="alert">
						{error}
					</p>
				) : (
					<p role="status">Reading request…</p>
				)}
			</div>
		);
	}
	const vm = review?.runtime_effect === "scratch";
	const groups = review?.groups?.length
		? review.groups
		: status?.groups?.length
			? status.groups
			: [
					{
						label: "Requested change",
						summary: review?.summary || status?.summary || [],
					},
				];
	return (
		<div className="request-detail">
			<h1>{vm ? "Scratch VM" : "Settings request"}</h1>
			{(!vm || !pending) && (
				<p className="subtitle" role="status">
					{name} · {status.status_label}
				</p>
			)}
			<div className="review-actions" key="actions">
				<button type="button" ref={back} onClick={onBack}>
					<ArrowLeft size={18} />
					Back
				</button>
				{pending && (
					<button
						type="button"
						className="primary"
						disabled={
							!review?.ready ||
							busy ||
							(Boolean(unconfirmed) && unconfirmed !== "approve")
						}
						onClick={() => decide("approve")}
					>
						{busy ? <LoaderCircle className="spin" size={18} /> : null}
						{review?.approve_label || "Approve changes"}
					</button>
				)}
			</div>
			{vm && pending && (
				<section className="request-consequences">
					<strong>{review.notes[0]}</strong>
					{review.notes.slice(1).map((note) => (
						<p key={note}>{note}</p>
					))}
				</section>
			)}
			{decisionError ? (
				<p className="error" role="alert" ref={errorRef} tabIndex={-1}>
					{decisionError}
				</p>
			) : null}
			{error ? (
				<p className="error" role="alert">
					{error}
				</p>
			) : null}
			{!vm && pending && (
				<p className="subtitle">
					These are the agent’s changes. Your own saved drafts stay separate.
				</p>
			)}
			{pending && (
				<div className="request-actions">
					<button
						type="button"
						disabled={
							!review ||
							busy ||
							(Boolean(unconfirmed) && unconfirmed !== "reject")
						}
						onClick={() => decide("reject")}
					>
						Reject request
					</button>
					<button
						type="button"
						disabled={busy}
						onClick={() => setRefresh((value) => value + 1)}
					>
						<RefreshCw size={20} /> Refresh review and status
					</button>
				</div>
			)}
			{(!vm || !pending) && (
				<section className="form-section">
					<h2>Requested changes</h2>
					{groups.map((group) => (
						<section className="request-group" key={group.label}>
							<h3>{group.label}</h3>
							<ul>
								{group.summary.map((line) => (
									<li key={line}>{line}</li>
								))}
							</ul>
						</section>
					))}
				</section>
			)}
			<section className="form-section">
				<h2>Agent’s reason</h2>
				<p className="request-reason">
					{review?.reason ||
						status?.reason ||
						"No reason is available for this request."}
				</p>
			</section>
			{review && !vm && pending ? (
				<section className="form-section request-consequences">
					<h2>What will happen</h2>
					{review.notes.map((note) => (
						<p key={note}>{note}</p>
					))}
					{review.message ? <p className="notice">{review.message}</p> : null}
					{!review.ready ? (
						<button type="button" onClick={onSettings}>
							Open sandbox settings
						</button>
					) : null}
					{review.information?.length ? (
						<details className="explanation">
							<summary>Explain</summary>
							{review.information.map((note) => (
								<p key={note}>{note}</p>
							))}
						</details>
					) : null}
				</section>
			) : null}
			{status?.host_error ? (
				<section className="form-section">
					<h2>Diagnostic</h2>
					<p className="error request-reason">{status.host_error}</p>
				</section>
			) : null}
		</div>
	);
}
