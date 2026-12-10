import { ChevronDown, CircleCheck, LoaderCircle } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { CollectionTable } from "./CollectionTable";
import { JobStatus } from "./JobsView";
import { Tabs } from "./Tabs";
import type { Job } from "./types";
import "./CleanupReview.css";

export interface CleanupGroup {
	kind: "containers" | "volumes" | "networks";
	label: string;
	names: string[];
	warnings: string[];
	backup: string[];
}
export interface CleanupReviewData {
	available?: boolean;
	id?: string;
	instance?: string;
	name: string;
	title?: string;
	confirmation?: string;
	summary?: string[];
	kept?: string[];
	groups?: CleanupGroup[];
	files?: { name: string; kind: string }[];
}
export interface CleanupConsent {
	confirmation: string;
	acknowledgements: string[];
}

/** Present exact native deletion scope while the owning form retains its work. */
export function CleanupReview({
	review,
	loading,
	busy,
	error,
	pending,
	job,
	onApply,
	onCancel,
	onRefresh,
	onCheck,
	onForgetReceipt,
}: {
	review: CleanupReviewData | null;
	loading: boolean;
	busy: boolean;
	error: string;
	pending: boolean;
	job: Job | null;
	onApply: (consent: CleanupConsent) => void;
	onCancel: () => void;
	onRefresh: () => void;
	onCheck: () => void;
	onForgetReceipt?: () => void;
}) {
	const dialog = useRef<HTMLDialogElement>(null),
		heading = useRef<HTMLHeadingElement>(null);
	const content = useRef<HTMLDivElement>(null);
	const titleID = useId(),
		fieldID = useId();
	const owner = review?.id;
	const fresh = {
		owner,
		confirmation: "",
		acknowledgements: [] as string[],
		selected: "",
		forget: false,
	};
	const [approval, setApproval] = useState(fresh);
	const current = approval.owner === owner ? approval : fresh;
	const { confirmation, acknowledgements, selected, forget } = current;
	function change(update: (value: typeof fresh) => Partial<typeof fresh>) {
		setApproval((previous) => {
			const value = previous.owner === owner ? previous : fresh;
			return { ...value, ...update(value) };
		});
	}
	const setConfirmation = (value: string) =>
		change(() => ({ confirmation: value }));
	const setSelected = (value: string) => change(() => ({ selected: value }));
	const setForget = (value: boolean) => change(() => ({ forget: value }));
	const setAcknowledgements = (update: (values: string[]) => string[]) =>
		change((value) => ({ acknowledgements: update(value.acknowledgements) }));

	useEffect(() => {
		const current = dialog.current,
			previous = document.activeElement;
		current?.showModal();
		heading.current?.focus();
		return () => {
			current?.close();
			if (previous instanceof HTMLElement && previous.isConnected)
				previous.focus({ preventScroll: true });
		};
	}, []);
	const outcome = job ? `${job.id}:${job.status}` : "";
	useEffect(() => {
		if ((outcome || pending || error) && content.current)
			content.current.scrollTop = 0;
	}, [outcome, pending, error]);
	const group =
		review?.groups?.find((row) => row.kind === selected) || review?.groups?.[0];
	const complete = Boolean(
		review?.id &&
			confirmation === review.confirmation &&
			(review.groups || []).every((row) => acknowledgements.includes(row.kind)),
	);
	const disabled = loading || busy || pending || Boolean(job);
	const accepted = job?.status === "succeeded";
	const terminal = job && !["admitted", "running"].includes(job.status);
	return (
		<dialog
			className="modal cleanup-dialog"
			ref={dialog}
			aria-labelledby={titleID}
			onCancel={(event) => {
				event.preventDefault();
				onCancel();
			}}
		>
			<h2 id={titleID} ref={heading} tabIndex={-1}>
				{review?.title ||
					(review?.available ? "No conflicting resources" : "Review cleanup")}
			</h2>
			<div className="modal-body cleanup-content" ref={content}>
				{loading && (
					<p role="status">
						<LoaderCircle size={16} className="spin" /> Reading the exact
						cleanup scope…
					</p>
				)}
				{error && (
					<div role="alert" className="notice">
						{error}
					</div>
				)}
				{job && (
					<div className="notice">
						<div role="status">
							<JobStatus status={job.status} />
						</div>
						{job.error ? (
							<p>{job.error}</p>
						) : (
							<p>
								{job.status === "succeeded"
									? job.completion || "The reviewed cleanup completed."
									: "This operation is recorded in Jobs. Closing this review keeps its result."}
							</p>
						)}
					</div>
				)}
				{pending && !job && (
					<div className="notice">
						<p>
							The submission is unconfirmed. Check that exact operation before
							making another review.
						</p>
						{onForgetReceipt && !forget && (
							<button
								type="button"
								disabled={busy}
								onClick={() => setForget(true)}
							>
								Forget only this browser receipt…
							</button>
						)}
						{onForgetReceipt && forget && (
							<>
								<p>
									Forget this browser’s unconfirmed cleanup lookup for{" "}
									{review?.name}? Accepted work and its host job record are
									kept. Check Jobs before approving another deletion.
								</p>
								<div className="group-actions">
									<button
										type="button"
										onClick={() => setForget(false)}
										disabled={busy}
									>
										Keep receipt
									</button>
									<button
										type="button"
										className="danger"
										disabled={busy}
										onClick={onForgetReceipt}
									>
										Forget browser receipt
									</button>
								</div>
							</>
						)}
					</div>
				)}
				{review?.available ? (
					<p className="cleanup-available">
						<CircleCheck size={18} /> This name has no conflicting container
						resources. Return to your draft and review creation when ready.
					</p>
				) : (
					review && (
						<>
							<p className="cleanup-target">
								Target: <strong>{review.name}</strong>
							</p>
							{!!review.summary?.length && (
								<ul>
									{review.summary.map((text) => (
										<li key={text}>{text}</li>
									))}
								</ul>
							)}
							{review.groups?.length ? (
								<Tabs
									label="Cleanup resource groups"
									selected={group?.kind || ""}
									onSelect={setSelected}
									items={review.groups.map((row) => ({
										id: row.kind,
										label: `${row.label} (${row.names.length})${acknowledgements.includes(row.kind) ? " · Confirmed" : ""}`,
									}))}
								>
									{group && (
										<div className="cleanup-group">
											<ul>
												{group.warnings.map((text) => (
													<li key={text}>{text}</li>
												))}
											</ul>
											<CollectionTable
												label={`Conflicting ${group.kind}`}
												variant="names"
												rows={group.names.map((name) => ({
													id: name,
													name,
													description: group.label,
													version: "Will be deleted",
													details: [
														["Name", name],
														["Type", group.label],
														["Effect", "Will be permanently deleted"],
													],
													actions: null,
												}))}
											/>
											{!!group.backup.length && (
												<details className="expand-group">
													<summary>
														<ChevronDown size={18} />
														<span>Back up volumes before deletion</span>
													</summary>
													<div className="accordion-body">
														<p>
															Run these commands on this computer before
															deleting. Choose new output filenames and verify
															the archives.
														</p>
														{group.backup.map((command) => (
															<pre key={command}>
																<code>{command}</code>
															</pre>
														))}
													</div>
												</details>
											)}
											<label className="cleanup-ack">
												<input
													type="checkbox"
													disabled={disabled}
													checked={acknowledgements.includes(group.kind)}
													onChange={(event) =>
														setAcknowledgements((previous) =>
															event.target.checked
																? [
																		...previous.filter(
																			(kind) => kind !== group.kind,
																		),
																		group.kind,
																	]
																: previous.filter(
																		(kind) => kind !== group.kind,
																	),
														)
													}
												/>
												I understand all {group.names.length} listed{" "}
												{group.kind} will be permanently deleted.
											</label>
										</div>
									)}
								</Tabs>
							) : null}
							{review.files && (
								<CollectionTable
									label="Partial creation files"
									variant="names"
									rows={review.files.map((row) => ({
										id: row.name,
										name: `${row.kind} · ${row.name}`,
										description: row.kind,
										version: "Will be deleted",
										details: [
											["Name", row.name],
											["Type", row.kind],
											["Effect", "Will be permanently deleted"],
										],
										actions: null,
									}))}
								/>
							)}
							{!!review.kept?.length && (
								<section className="cleanup-kept" aria-label="What is kept">
									<h3>Kept</h3>
									<ul>
										{review.kept.map((text) => (
											<li key={text}>{text}</li>
										))}
									</ul>
								</section>
							)}
							{!job && (
								<div className="field">
									<label htmlFor={fieldID}>
										Type {review.confirmation} to confirm deletion
									</label>
									<input
										id={fieldID}
										autoComplete="off"
										value={confirmation}
										disabled={disabled}
										onChange={(event) => setConfirmation(event.target.value)}
									/>
								</div>
							)}
						</>
					)
				)}
			</div>
			<div className="cleanup-actions">
				<button
					type="button"
					className={accepted ? "primary" : undefined}
					onClick={onCancel}
				>
					{accepted ? "Return to draft" : "Back"}
				</button>
				{busy && (
					<span role="status">
						<LoaderCircle size={16} className="spin" /> Working…
					</span>
				)}
				{pending && !job ? (
					<button
						type="button"
						className="primary"
						disabled={busy || loading}
						onClick={onCheck}
					>
						Retry exact cleanup
					</button>
				) : job && !accepted ? (
					<button
						type="button"
						disabled={busy}
						onClick={terminal ? onRefresh : onCheck}
					>
						{terminal ? "Review remaining state" : "Refresh result"}
					</button>
				) : accepted || review?.available ? null : review?.id ? (
					<button
						type="button"
						className="danger"
						disabled={disabled || !complete}
						onClick={() =>
							onApply({ confirmation, acknowledgements: [...acknowledgements] })
						}
					>
						{review.groups
							? "Delete listed resources"
							: "Delete incomplete creation"}
					</button>
				) : (
					<button type="button" disabled={loading || busy} onClick={onRefresh}>
						Read cleanup scope again
					</button>
				)}
			</div>
		</dialog>
	);
}
