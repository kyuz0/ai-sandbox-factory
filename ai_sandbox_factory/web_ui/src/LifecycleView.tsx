import { ArrowLeft, ChevronDown, LoaderCircle } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { APIError, api, newID } from "./api";
import type { ScratchNetwork } from "./ScratchFields";
import type { Job } from "./types";
import { useActionError } from "./useActionError";

export type ScratchAction =
	`scratch-${"create" | "start" | "stop" | "reset" | "delete" | "resize" | "recover" | "network"}`;
export type ScratchParams =
	ScratchNetwork | { cpus: number; memory_gib: number; disk_gib: number };
export type LifecycleAction =
	| ScratchAction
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
	revision,
	params,
	onBack,
	onJob,
}: {
	name: string;
	action: LifecycleAction;
	instance?: string;
	revision?: string;
	params?: ScratchParams;
	onBack: () => void;
	onJob: (job: Job) => void;
}) {
	const [review, setReview] = useState<Review | null>(null);
	const [error, setError, errorRef] = useActionError<HTMLDivElement>();
	const deleting = action === "delete";
	const back = useRef<HTMLButtonElement>(null);
	const [preserve, setPreserve] = useState(false);
	const [confirmation, setConfirmation] = useState("");
	const [busy, setBusy] = useState(false);
	const [unconfirmed, setUnconfirmed] = useState(false);
	const [version, setVersion] = useState(0);
	const [refused, setRefused] = useState(false);
	const invocation = useRef(newID());
	const live = useRef(true);
	const scratch = action.startsWith("scratch-");
	useEffect(() => {
		if (scratch) {
			back.current?.focus();
			back.current?.closest(".lifecycle-detail")?.scrollIntoView();
		}
	}, [scratch]);
	useEffect(() => {
		let active = true;
		live.current = true;
		if (version > 0) {
			setReview(null);
			setError("");
			setRefused(false);
			invocation.current = newID();
		}
		void api<Review>(
			`/api/sandboxes/${encodeURIComponent(name)}/lifecycle-review`,
			{
				action,
				...(preserve ? { preserve_activity: true } : {}),
				...(instance ? { instance } : {}),
				...(revision ? { revision } : {}),
				...(params ? { params } : {}),
			},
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
	}, [name, action, instance, version, preserve, revision, params, setError]);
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
	const containers =
		review &&
		(review.containers.length ? (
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
		));
	return (
		<div
			className={
				deleting ? "lifecycle-detail delete-review" : "lifecycle-detail"
			}
		>
			<h1>{review?.title || "Review sandbox action"}</h1>
			{!deleting && <p className="subtitle">{name}</p>}
			<div className="review-actions">
				<button type="button" ref={back} onClick={onBack}>
					<ArrowLeft size={18} /> Back
				</button>
				{deleting ? (
					<div className="field">
						<label htmlFor="delete-confirmation">
							Type <strong>{name}</strong> to confirm
						</label>
						<input
							id="delete-confirmation"
							value={confirmation}
							disabled={busy || unconfirmed}
							autoComplete="off"
							autoCapitalize="none"
							spellCheck={false}
							aria-describedby="delete-summary"
							onChange={(event) => setConfirmation(event.target.value)}
						/>
					</div>
				) : null}
				<button
					type="button"
					className={
						["delete", "scratch-reset", "scratch-delete"].includes(action)
							? "danger"
							: "primary"
					}
					onClick={() => void apply()}
					disabled={
						busy || refused || !review || confirmation !== review.confirmation
					}
				>
					{busy ? <LoaderCircle className="spin" size={18} /> : null}
					{unconfirmed && !busy
						? "Retry same submission"
						: review?.title || (deleting ? "Delete sandbox" : "Apply")}
				</button>
			</div>
			{deleting && (
				<div className="preserve-activity">
					<label>
						<input
							type="checkbox"
							checked={preserve}
							disabled={busy || unconfirmed || (!review && !error)}
							aria-describedby="activity-note"
							onChange={(event) => {
								setReview(null);
								setError("");
								setRefused(false);
								invocation.current = newID();
								setPreserve(event.target.checked);
							}}
						/>{" "}
						Preserve activity history
					</label>
					<p id="activity-note">
						Keep recent lifecycle, network and permission records in Activity →
						Saved until you delete the copy. These records can reveal sites you
						visited. Saving may start the shared permission service.
					</p>
				</div>
			)}
			{error ? (
				<div role="alert" className="error" ref={errorRef} tabIndex={-1}>
					{error}
					{refused || !review ? (
						<button
							type="button"
							onClick={
								scratch
									? onBack
									: () => {
											setConfirmation("");
											setVersion((value) => value + 1);
										}
							}
						>
							{scratch ? "Refresh VM status" : "Review current state"}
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
			{review && deleting ? (
				<section id="delete-summary" className="delete-summary">
					<h2>What will be permanently deleted</h2>
					{review.summary.map((line, index) => (
						<p key={line}>{index === 0 ? line : <strong>{line}</strong>}</p>
					))}
					<h2>What is kept</h2>
					<p>{review.kept.join(" ")}</p>
					{review.containers.length > 0 && (
						<details>
							<summary>
								<ChevronDown size={16} aria-hidden="true" />
								Current containers ({review.containers.length})
							</summary>
							{containers}
						</details>
					)}
				</section>
			) : review && scratch ? (
				<section className="form-section">
					{review.summary.slice(1).map((line) => (
						<p key={line}>{line}</p>
					))}
				</section>
			) : review ? (
				<>
					<section className="form-section">
						<h2>What will happen</h2>
						{review.summary.map((line) => (
							<p key={line}>{line}</p>
						))}
						<p className="subtitle">
							Accepted jobs continue if you close this page.
						</p>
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
						{containers}
					</section>
				</>
			) : null}
		</div>
	);
}
