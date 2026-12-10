import { useCallback, useEffect, useRef, useState } from "react";
import {
	APIError,
	api,
	type CleanupSubmission,
	clearCleanupSubmission,
	newID,
	readCleanupSubmissions,
	saveCleanupSubmission,
} from "./api";
import {
	type CleanupConsent,
	CleanupReview,
	type CleanupReviewData,
} from "./CleanupReview";
import { CollectionTable } from "./CollectionTable";
import type { Job } from "./types";

export type CleanupTarget =
	| { kind: "conflicts"; name: string; draft: string; revision: number }
	| { kind: "incomplete"; name: string; instance: string }
	| { kind: "receipt"; receipt: CleanupSubmission };
interface Review extends CleanupReviewData {
	action?: "conflicts" | "incomplete";
	source_draft?: { id: string; revision: number };
}

/** Own public cleanup consent independently of the still-mounted creation form. */
export function CreationCleanup({
	target,
	onClose,
	onResult,
}: {
	target: CleanupTarget;
	onClose: () => void;
	onResult?: () => void;
}) {
	const [review, setReview] = useState<Review | null>(null),
		[loading, setLoading] = useState(true),
		[busy, setBusy] = useState(false),
		[error, setError] = useState(""),
		[job, setJob] = useState<Job | null>(null),
		[receipt, setReceipt] = useState<CleanupSubmission | null>(null);
	const live = useRef(false),
		generation = useRef(0),
		currentReview = useRef(review),
		currentReceipt = useRef(receipt),
		submitting = useRef(false),
		result = useRef(onResult);
	currentReview.current = review;
	currentReceipt.current = receipt;
	result.current = onResult;
	const adopt = useCallback((value: CleanupSubmission | null) => {
		currentReceipt.current = value;
		setReceipt(value);
	}, []);
	function checkedJob(value: Job, sent: CleanupSubmission) {
		if (
			value.id !== sent.review ||
			value.name !== sent.name ||
			value.invocation !== sent.invocation ||
			value.kind !== "creation-cleanup"
		)
			throw new Error(
				"The cleanup reply belongs to another operation. The exact browser receipt is kept; check Jobs.",
			);
		return value;
	}
	const readReceipt = useCallback(
		async (value: CleanupSubmission, owner: number) => {
			const saved = await api<Review>(
				`/api/creation/cleanup-reviews/${value.review}`,
			);
			if (
				saved.id !== value.review ||
				saved.instance !== value.instance ||
				saved.name !== value.name
			)
				throw new Error(
					"The saved review does not match this cleanup receipt. The receipt is kept; check Jobs.",
				);
			if (live.current && generation.current === owner) setReview(saved);
		},
		[],
	);
	const load = useCallback(
		async (fresh = false) => {
			const owner = ++generation.current;
			setLoading(true);
			setError("");
			setJob(null);
			setReview(null);
			try {
				{
					const name =
						target.kind === "receipt" ? target.receipt.name : target.name;
					const saved = readCleanupSubmissions(name);
					if (saved.errors.length) throw new Error(saved.errors.join(" "));
					const existing =
						target.kind === "receipt" && !fresh
							? target.receipt
							: saved.values.find(
									(row) =>
										target.kind !== "incomplete" ||
										row.instance === target.instance,
								);
					if (existing) {
						adopt(existing);
						await readReceipt(existing, owner);
						return;
					}
				}
				adopt(null);
				let source = target;
				if (source.kind === "receipt") {
					const prior = await api<Review>(
						`/api/creation/cleanup-reviews/${source.receipt.review}`,
					);
					source =
						prior.action === "conflicts" && prior.source_draft
							? {
									kind: "conflicts",
									name: prior.name,
									draft: prior.source_draft.id,
									revision: prior.source_draft.revision,
								}
							: {
									kind: "incomplete",
									name: prior.name,
									instance: source.receipt.instance,
								};
				}
				const next =
					source.kind === "conflicts"
						? await api<Review>("/api/creation/cleanup-review", {
								draft: source.draft,
								revision: source.revision,
							})
						: await api<Review>(
								`/api/sandboxes/${encodeURIComponent(source.name)}/incomplete-cleanup-review`,
								{ instance: source.instance },
							);
				if (live.current && generation.current === owner) setReview(next);
			} catch (reason) {
				if (live.current && generation.current === owner)
					setError(String(reason));
			} finally {
				if (live.current && generation.current === owner) setLoading(false);
			}
		},
		[target, adopt, readReceipt],
	);
	useEffect(() => {
		live.current = true;
		void load();
		return () => {
			live.current = false;
			generation.current++;
		};
	}, [load]);
	async function submit(sent: CleanupSubmission) {
		if (submitting.current) return;
		submitting.current = true;
		setBusy(true);
		setError("");
		const owner = generation.current;
		try {
			saveCleanupSubmission(sent);
			adopt(sent);
			const { name, ...body } = sent;
			const path = sent.acknowledgements
				? "/api/creation/cleanup-apply"
				: `/api/sandboxes/${encodeURIComponent(name)}/incomplete-cleanup-apply`;
			const next = checkedJob(await api<Job>(path, body), sent);
			clearCleanupSubmission(sent);
			if (live.current && generation.current === owner) {
				adopt(null);
				setJob(next);
				result.current?.();
			}
		} catch (reason) {
			if (reason instanceof APIError && reason.admission === "not-admitted") {
				clearCleanupSubmission(sent);
				if (live.current && generation.current === owner) {
					adopt(null);
					setReview(null);
				}
			}
			if (live.current && generation.current === owner)
				setError(String(reason));
		} finally {
			submitting.current = false;
			if (live.current && generation.current === owner) setBusy(false);
		}
	}
	function apply(
		consent: CleanupConsent,
		displayed: string | undefined,
		owner: number,
	) {
		const selected = currentReview.current;
		if (
			!selected?.id ||
			!selected.instance ||
			selected.id !== displayed ||
			owner !== generation.current ||
			currentReceipt.current ||
			submitting.current ||
			consent.confirmation !== selected.confirmation
		)
			return;
		const required = (selected.groups || []).map((row) => row.kind).sort();
		if (
			JSON.stringify([...consent.acknowledgements].sort()) !==
			JSON.stringify(required)
		)
			return;
		void submit({
			name: selected.name,
			review: selected.id,
			instance: selected.instance,
			invocation: newID(),
			confirmation: consent.confirmation,
			...(selected.action === "conflicts"
				? { acknowledgements: required }
				: {}),
		});
	}
	const refreshJob = useCallback(async () => {
		if (!job || submitting.current) return;
		const selected = job;
		const owner = generation.current;
		try {
			const next = await api<Job>(`/api/jobs/${selected.id}`);
			if (
				next.id !== selected.id ||
				next.invocation !== selected.invocation ||
				next.kind !== "creation-cleanup"
			)
				throw new Error("The job reply belongs to another operation.");
			if (live.current && generation.current === owner) {
				setJob(next);
				setError("");
				if (!["admitted", "running"].includes(next.status)) result.current?.();
			}
		} catch (reason) {
			if (live.current && generation.current === owner)
				setError(String(reason));
		}
	}, [job]);
	useEffect(() => {
		if (!job || !["admitted", "running"].includes(job.status)) return;
		const timer = window.setTimeout(() => void refreshJob(), 1000);
		return () => window.clearTimeout(timer);
	}, [job, refreshJob]);
	const displayed = review?.id,
		owner = generation.current;
	return (
		<CleanupReview
			review={review}
			loading={loading}
			busy={busy}
			error={error}
			pending={!!receipt}
			job={job}
			onApply={(consent) => apply(consent, displayed, owner)}
			onCancel={onClose}
			onRefresh={() => void load(true)}
			onCheck={() => {
				if (currentReceipt.current) void submit(currentReceipt.current);
				else void refreshJob();
			}}
			onForgetReceipt={
				receipt
					? () => {
							clearCleanupSubmission(receipt);
							adopt(null);
							setReview(null);
							setError(
								"The browser receipt was removed. Host jobs and current contents are kept; check Jobs before another deletion.",
							);
						}
					: undefined
			}
		/>
	);
}

export function CleanupRecovery({
	root,
	onOpen,
}: {
	root: string;
	onOpen: (target: CleanupTarget) => void;
}) {
	const [receipts, setReceipts] = useState(() => readCleanupSubmissions());
	useEffect(() => {
		if (!root) return;
		const update = () => setReceipts(readCleanupSubmissions());
		update();
		window.addEventListener("factory-creation-cleanup-receipts", update);
		return () =>
			window.removeEventListener("factory-creation-cleanup-receipts", update);
	}, [root]);
	if (!receipts.values.length && !receipts.errors.length) return null;
	return (
		<section className="notice" aria-label="Unconfirmed cleanup submissions">
			<p>
				Unconfirmed cleanup submissions are kept. Retry the exact operation
				before approving another deletion.
			</p>
			<CollectionTable
				label="Saved cleanup receipts"
				searchHint="Search cleanup receipts…"
				rows={receipts.values.map((row) => ({
					id: row.review,
					name: row.name,
					description: "Unconfirmed cleanup",
					version: "",
					details: [
						["Sandbox", row.name],
						["Review", row.review],
					],
					actions: (
						<button
							type="button"
							onClick={() => onOpen({ kind: "receipt", receipt: row })}
						>
							Check cleanup
						</button>
					),
				}))}
			/>
			{[...new Set(receipts.errors)].map((text) => (
				<p role="alert" key={text}>
					{text}
				</p>
			))}
		</section>
	);
}
