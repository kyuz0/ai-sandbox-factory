import { ArrowLeft, LoaderCircle } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { APIError, api, newID } from "./api";
import type { Job } from "./types";
import { useFooterSpace } from "./useFooterSpace";

export type LifecycleAction =
	| "start"
	| "repair"
	| "stop"
	| "delete"
	| "open"
	| "open-browser"
	| "rebuild"
	| "container-updates"
	| "primary-import"
	| "stop-editor";
interface Review {
	id: string;
	instance: string;
	name: string;
	title: string;
	summary: string[];
	kept: string[];
	confirmation: string;
	containers: { id: string; name: string; state: string }[];
}

export function LifecycleView({
	name,
	action,
	instance,
	onBack,
	onJob,
}: {
	name: string;
	action: LifecycleAction;
	instance?: string;
	onBack: () => void;
	onJob: (job: Job) => void;
}) {
	const [review, setReview] = useState<Review | null>(null);
	const [error, setError] = useState("");
	const [confirmation, setConfirmation] = useState("");
	const [busy, setBusy] = useState(false);
	const [unconfirmed, setUnconfirmed] = useState(false);
	const [version, setVersion] = useState(0);
	const [refused, setRefused] = useState(false);
	const invocation = useRef(newID());
	const live = useRef(true);
	const footer = useFooterSpace();
	useEffect(() => {
		let active = true;
		live.current = true;
		if (version > 0) {
			setReview(null);
			setError("");
			setConfirmation("");
			setRefused(false);
			invocation.current = newID();
		}
		void api<Review>(
			`/api/sandboxes/${encodeURIComponent(name)}/lifecycle-review`,
			{ action, ...(instance ? { instance } : {}) },
		)
			.then((value) => {
				if (active) setReview(value);
			})
			.catch((reason) => {
				if (active)
					setError(reason instanceof Error ? reason.message : String(reason));
			});
		return () => {
			active = false;
			live.current = false;
		};
	}, [name, action, instance, version]);
	async function apply() {
		if (!review || busy) return;
		setBusy(true);
		setError("");
		setUnconfirmed(true);
		try {
			const job = await api<Job>(
				`/api/sandboxes/${encodeURIComponent(name)}/lifecycle-apply`,
				{
					review: review.id,
					instance: review.instance,
					invocation: invocation.current,
					confirmation,
				},
			);
			if (live.current) onJob(job);
		} catch (reason) {
			if (!live.current) return;
			const message = reason instanceof Error ? reason.message : String(reason);
			if (reason instanceof APIError && reason.admission === "not-admitted") {
				setUnconfirmed(false);
				setRefused(true);
				setError(message);
			} else {
				setError(`${message} Check Jobs or retry this exact submission.`);
			}
		} finally {
			if (live.current) setBusy(false);
		}
	}
	return (
		<div className="settings-page lifecycle-detail">
			<button type="button" className="breadcrumb" onClick={onBack}>
				<ArrowLeft size={20} /> Sandboxes
			</button>
			<h1>{review?.title || "Review sandbox action"}</h1>
			<p className="subtitle">{name}</p>
			{error ? (
				<div role="alert" className="error">
					{error}
					{refused || !review ? (
						<button
							type="button"
							onClick={() => setVersion((value) => value + 1)}
						>
							Review current state
						</button>
					) : null}
				</div>
			) : null}
			{!review && !error ? (
				<p role="status">
					<LoaderCircle className="spin" size={20} /> Reading the current
					sandbox…
				</p>
			) : null}
			{review ? (
				<>
					<section className="form-section">
						<h2>What will happen</h2>
						{review.summary.map((line) => (
							<p key={line}>{line}</p>
						))}
					</section>
					<section className="form-section">
						<h2>What is kept</h2>
						<ul>
							{review.kept.map((line) => (
								<li key={line}>{line}</li>
							))}
						</ul>
					</section>
					<section className="form-section">
						<h2>Current containers</h2>
						{review.containers.length ? (
							<ul className="lifecycle-containers">
								{review.containers.map((row) => (
									<li key={row.id}>
										<strong>{row.name}</strong>
										<span>{row.state}</span>
										<code>{row.id.slice(0, 12)}</code>
									</li>
								))}
							</ul>
						) : (
							<p>No containers are currently saved for this sandbox.</p>
						)}
					</section>
					{review.confirmation ? (
						<section className="form-section">
							<h2>Confirm deletion</h2>
							<p>This permanently removes the private data listed above.</p>
							<div className="field">
								<label htmlFor="delete-confirmation">
									Type {name} to confirm
								</label>
								<input
									id="delete-confirmation"
									value={confirmation}
									disabled={busy || unconfirmed}
									autoComplete="off"
									onChange={(event) => setConfirmation(event.target.value)}
								/>
							</div>
						</section>
					) : null}
				</>
			) : null}
			<footer ref={footer} className="draft-footer lifecycle-actions">
				<span>Accepted jobs continue if you close this page.</span>
				<button type="button" onClick={onBack}>
					Back
				</button>
				<button
					type="button"
					className={action === "delete" ? "danger" : "primary"}
					onClick={() => void apply()}
					disabled={
						busy || refused || !review || confirmation !== review.confirmation
					}
				>
					{busy ? <LoaderCircle className="spin" size={18} /> : null}
					{unconfirmed && !busy
						? "Retry same submission"
						: review?.title || "Apply"}
				</button>
			</footer>
		</div>
	);
}
