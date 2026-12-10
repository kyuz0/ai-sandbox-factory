import { ArrowLeft, ChevronDown, LoaderCircle } from "lucide-react";
import {
	type RefObject,
	useCallback,
	useEffect,
	useRef,
	useState,
} from "react";
import {
	APIError,
	api,
	clearSandboxSubmission,
	newID,
	readSandboxSubmission,
	type ServiceSubmission,
	saveSandboxSubmission,
} from "./api";
import { CollectionTable } from "./CollectionTable";
import { DraftQueue } from "./draftQueue";
import { DiscardDialog } from "./SettingsView";
import type { Draft, Job } from "./types";
import { useFooterSpace } from "./useFooterSpace";

interface Review {
	id: string;
	name: string;
	instance: string;
	action: string;
	summary: string[];
	kept: string[];
}
const action = "install-system-packages";
export function PackageInstallView({
	name,
	instance,
	guard,
	onBack,
	onJob,
}: {
	name: string;
	instance: string;
	guard: RefObject<(() => Promise<void>) | null>;
	onBack: () => void;
	onJob: (job: Job) => void;
}) {
	const path = `/api/sandboxes/${encodeURIComponent(name)}`;
	const [text, setText] = useState("");
	const [drafts, setDrafts] = useState<Draft[]>([]);
	const [ready, setReady] = useState(false);
	const metadataOwner = useRef(0);
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState("");
	const [saved, setSaved] = useState({ saving: false, error: "", revision: 0 });
	const [review, setReview] = useState<Review | null>(null);
	const [pending, setPending] = useState<ServiceSubmission | null>(null);
	const [recoveryError, setRecoveryError] = useState("");
	const [discard, setDiscard] = useState(false);
	const current = useRef(true);
	const saver = useRef<DraftQueue | null>(null);
	if (!saver.current)
		saver.current = new DraftQueue(
			{ id: newID(), revision: 0 },
			(identity, sections) =>
				api<Draft>(`${path}/package-draft`, {
					...identity,
					instance,
					text: sections[0].values.text,
				}),
			(status) => {
				if (current.current)
					setSaved({
						saving: status.saving,
						error: status.error,
						revision: status.identity.revision,
					});
			},
		);
	const queue = saver.current;
	const footer = useFooterSpace();
	const loadDrafts = useCallback(() => {
		const request = ++metadataOwner.current;
		setReady(false);
		setError("");
		void api<{ name: string; instance: string; drafts: Draft[] }>(
			`${path}/package-drafts`,
			{ instance },
		)
			.then((value) => {
				if (request !== metadataOwner.current) return;
				if (value.instance !== instance || value.name !== name)
					throw new Error(
						"The package drafts belong to another sandbox instance.",
					);
				setDrafts(value.drafts);
				setReady(true);
			})
			.catch((reason) => {
				if (request === metadataOwner.current) setError(String(reason));
			});
	}, [name, instance, path]);
	useEffect(() => {
		current.current = true;
		const flush = () => queue.flush();
		guard.current = flush;
		function protect(event: BeforeUnloadEvent) {
			if (queue.pending || queue.failure) {
				event.preventDefault();
				event.returnValue = "";
			}
		}
		window.addEventListener("beforeunload", protect);
		try {
			setPending(readSandboxSubmission(name, instance, "packages"));
			setRecoveryError("");
		} catch (reason) {
			setRecoveryError(String(reason));
		}
		loadDrafts();
		return () => {
			++metadataOwner.current;
			current.current = false;
			if (guard.current === flush) guard.current = null;
			window.removeEventListener("beforeunload", protect);
		};
	}, [name, instance, queue, guard, loadDrafts]);
	async function resume(id: string) {
		setBusy(true);
		setError("");
		try {
			await queue.flush();
			const draft = await api<Draft>(`/api/drafts/${id}`);
			if (!current.current) return;
			const section = draft.sections[0];
			if (
				draft.id !== id ||
				draft.name !== `@packages:${name}` ||
				draft.instance !== instance ||
				draft.sections.length !== 1 ||
				section?.section !== "packages" ||
				typeof section.values.text !== "string"
			)
				throw new Error(
					"This package draft belongs to a different sandbox or operation.",
				);
			queue.adopt({ id: draft.id, revision: draft.revision });
			setText(section.values.text);
			setReview(null);
		} catch (reason) {
			if (current.current) setError(String(reason));
		} finally {
			if (current.current) setBusy(false);
		}
	}
	async function prepare() {
		setBusy(true);
		setError("");
		try {
			await queue.flush();
			const result = await api<Review>(`${path}/lifecycle-review`, {
				action,
				instance,
				packages: text
					.trim()
					.split(/[,\s]+/)
					.filter(Boolean),
			});
			if (!current.current) return;
			if (
				result.name !== name ||
				result.instance !== instance ||
				result.action !== action
			)
				throw new Error(
					"The returned package review belongs to another sandbox or action.",
				);
			setReview(result);
		} catch (reason) {
			if (current.current) setError(String(reason));
		} finally {
			if (current.current) setBusy(false);
		}
	}
	async function install() {
		if (busy || (!review && !pending) || recoveryError) return;
		let receipt = pending;
		if (!receipt) {
			if (!review) return;
			receipt = {
				name,
				instance,
				review: review.id,
				invocation: newID(),
			};
		}
		setBusy(true);
		setError("");
		try {
			saveSandboxSubmission(receipt, "packages");
			setPending(receipt);
			const job = await api<Job>(`${path}/lifecycle-apply`, {
				instance,
				review: receipt.review,
				invocation: receipt.invocation,
				confirmation: "",
			});
			if (
				job.id !== receipt.review ||
				job.invocation !== receipt.invocation ||
				job.name !== name ||
				job.kind !== "lifecycle" ||
				!job.package_install
			)
				throw new Error(
					"The reply did not confirm this package installation. Check Jobs or retry the same submission.",
				);
			clearSandboxSubmission(receipt, "packages");
			if (current.current) {
				setPending(null);
				onJob(job);
			}
		} catch (reason) {
			const refused =
				reason instanceof APIError && reason.admission === "not-admitted";
			if (refused) clearSandboxSubmission(receipt, "packages");
			if (current.current) {
				if (refused) {
					setPending(null);
					setReview(null);
				}
				setError(String(reason));
			}
		} finally {
			if (current.current) setBusy(false);
		}
	}
	async function discardDraft() {
		if (pending || recoveryError || busy) return;
		setBusy(true);
		setError("");
		try {
			if (queue.failure) {
				queue.discardLocal({ id: newID(), revision: 0 });
			} else {
				await queue.flush();
				if (!current.current) return;
				const old = { ...queue.identity };
				if (old.revision)
					await api(`/api/drafts/${old.id}/discard`, {
						revision: old.revision,
					});
				if (!current.current) return;
				queue.adopt({ id: newID(), revision: 0 });
				setDrafts((previous) => previous.filter((row) => row.id !== old.id));
			}
			setText("");
			setReview(null);
			setDiscard(false);
		} catch (reason) {
			if (current.current) setError(String(reason));
		} finally {
			if (current.current) setBusy(false);
		}
	}
	const locked = busy || !!pending || !!recoveryError;
	return (
		<div className="settings-page lifecycle-detail">
			<button type="button" className="breadcrumb" onClick={onBack}>
				<ArrowLeft size={18} />
				Sandboxes
			</button>
			<h1>Install system packages in {name}</h1>
			{error && (
				<p className="error" role="alert">
					{error}
				</p>
			)}
			{recoveryError && (
				<p className="error" role="alert">
					{recoveryError}
				</p>
			)}
			{!ready &&
				(error ? (
					<button type="button" onClick={loadDrafts}>
						Read package drafts again
					</button>
				) : (
					<p role="status">
						<LoaderCircle className="spin" size={18} aria-hidden="true" />{" "}
						Reading package drafts…
					</p>
				))}
			{ready && !pending && !review && drafts.length > 0 && (
				<details className="form-section expand-group">
					<summary>
						<ChevronDown size={18} aria-hidden="true" />
						Saved package drafts
					</summary>
					<div className="accordion-body">
						<CollectionTable
							label="Package drafts"
							columnLabels={{
								name: "Packages",
								description: "Reference",
								version: "Revision",
							}}
							rows={drafts.map((draft) => ({
								id: draft.id,
								name: String(
									draft.sections[0].values.text || "Empty package draft",
								),
								description: draft.id.slice(0, 12),
								version: String(draft.revision),
								details: [["Draft reference", draft.id]],
								actions: (
									<button
										type="button"
										disabled={locked}
										onClick={() => void resume(draft.id)}
									>
										Resume draft
									</button>
								),
							}))}
						/>
					</div>
				</details>
			)}
			{pending ? (
				<section className="settings-panel form-section">
					<h2>Unconfirmed package installation</h2>
					<p>Check Jobs for the saved result or retry the exact submission.</p>
				</section>
			) : review ? (
				<section className="settings-panel form-section">
					<h2>Review package installation</h2>
					{review.summary.map((line) => (
						<p key={line}>{line}</p>
					))}
					<h3>What is kept</h3>
					<ul>
						{review.kept.map((line) => (
							<li key={line}>{line}</li>
						))}
					</ul>
				</section>
			) : (
				ready && (
					<section className="settings-panel form-section">
						<div className="field">
							<label htmlFor="package-names">Debian package names</label>
							<textarea
								id="package-names"
								rows={3}
								disabled={locked}
								value={text}
								onChange={(event) => {
									const value = event.target.value;
									setText(value);
									queue.queue([
										{ section: "packages", values: { text: value } },
									]);
								}}
							/>
							<p className="field-help">
								Separate names with spaces or commas, for example jq, curl.
							</p>
						</div>
					</section>
				)
			)}
			{saved.error && (
				<div role="alert" className="error">
					<p>{saved.error}</p>
					<button type="button" disabled={locked} onClick={() => queue.retry()}>
						Retry save
					</button>
					<button
						type="button"
						disabled={locked}
						onClick={() => queue.fork(newID())}
					>
						Save as new draft
					</button>
				</div>
			)}
			{discard && (
				<DiscardDialog
					kind="package"
					name={name}
					busy={busy}
					error={error}
					localOnly={!!queue.failure}
					onCancel={() => setDiscard(false)}
					onDiscard={() => void discardDraft()}
				/>
			)}
			<footer className="draft-footer lifecycle-actions" ref={footer}>
				<button
					type="button"
					disabled={
						busy ||
						(!pending &&
							!review &&
							(!!recoveryError || (!text && !saved.revision && !saved.error)))
					}
					onClick={
						pending
							? onBack
							: review
								? () => setReview(null)
								: () => {
										setError("");
										setDiscard(true);
									}
					}
				>
					{pending
						? "Back"
						: review
							? "Back to editing"
							: "Discard this draft…"}
				</button>
				<span>
					{saved.saving
						? "Saving…"
						: saved.revision
							? "Package draft saved on this computer"
							: ""}
				</span>
				<button
					type="button"
					className="primary"
					disabled={
						busy ||
						!!recoveryError ||
						(!pending && !review && (!ready || !text.trim() || !!saved.error))
					}
					onClick={() => void (pending || review ? install() : prepare())}
				>
					{busy
						? "Working…"
						: pending
							? "Retry exact submission"
							: review
								? "Install reviewed packages"
								: "Review package installation"}
				</button>
			</footer>
		</div>
	);
}
