import { ArrowLeft, LoaderCircle } from "lucide-react";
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
	clearLibrarySubmission,
	type LibrarySubmission,
	newID,
	readLibrarySubmission,
	saveLibrarySubmission,
} from "./api";
import { DraftQueue } from "./draftQueue";
import { ControlFields } from "./Fields";
import { changedForms, flatten, withSearchKeyForms } from "./forms";
import { KeepEditing, LeavePasswords } from "./LeavePasswords";
import { DiscardDialog, ReviewRows } from "./SettingsView";
import { keepAreaVisible } from "./settingsCategories";
import type { Control, Draft, Form, Job, Review, Value, Values } from "./types";
import { useActionError } from "./useActionError";
import { useFooterSpace } from "./useFooterSpace";

interface Receipt {
	revision: string;
	path: string;
	keys_path: string;
}
interface Payload {
	receipt: Receipt;
	sections: Form[];
	search_key_providers: string[];
}
interface Metadata {
	receipt: Receipt;
	controls: Control[];
	categories: { id: string; label: string }[];
	drafts: { id: string; revision: number; updated: number }[];
}

export function DefaultsView({
	guard,
	onBack,
	onJob,
}: {
	guard: RefObject<(() => Promise<void>) | null>;
	onBack: () => void;
	onJob: (job: Job) => void;
}) {
	const [data, setData] = useState<Metadata | null>(null);
	const [area, setArea] = useState("identity");
	const [edits, setEdits] = useState<Record<string, Values>>({});
	const snapshot = useRef<Record<string, Values>>({});
	const receipt = useRef<Receipt | null>(null);
	const [keys, setKeys] = useState<Record<string, string>>({});
	const privateKeys = useRef<Record<string, string>>({});
	const [keyIntent, setKeyIntent] = useState<string[]>([]);
	const keyProviders = useRef<string[]>([]);
	const [error, setError, errorRef] = useActionError<HTMLParagraphElement>();
	const [saveError, setSaveError] = useState("");
	const [saving, setSaving] = useState(false);
	const [busy, setBusy] = useState(false);
	const [reviewing, setReviewing] = useState(false);
	const [review, setReview] = useState<Review | null>(null);
	const [discard, setDiscard] = useState(false);
	const [localDiscard, setLocalDiscard] = useState(false);
	const [rebase, setRebase] = useState<{
		value: Payload;
		metadata: Metadata;
	} | null>(null);
	const [leaving, setLeaving] = useState(false);
	const leave = useRef<{
		resolve: () => void;
		reject: (error: Error) => void;
		promise: Promise<void>;
	} | null>(null);
	const [pending, setPending] = useState<LibrarySubmission | null>(null);
	const unconfirmed = useRef<LibrarySubmission | null>(null);
	const [recoveryError, setRecoveryError] = useState("");
	const [identity, setIdentity] = useState({ id: newID(), revision: 0 });
	const invocation = useRef<{ review: string; id: string } | null>(null);
	const version = useRef(0);
	const owner = useRef(0);
	const live = useRef(true);
	const controls = useRef<Control[]>([]);
	const footer = useFooterSpace();
	const queue = useRef<DraftQueue<Payload> | null>(null);
	if (!queue.current)
		queue.current = new DraftQueue<Payload>(
			identity,
			(id, payload) => api<Draft>("/api/defaults/draft", { ...id, ...payload }),
			(status) => {
				if (live.current) {
					setIdentity(status.identity);
					setSaving(status.saving);
					setSaveError(status.error);
				}
			},
		);
	const writer = queue.current;
	function payload(): Payload {
		if (!receipt.current)
			throw new Error("Load current defaults before editing.");
		return {
			receipt: receipt.current,
			sections: withSearchKeyForms(
				controls.current,
				changedForms(controls.current, snapshot.current),
				keyProviders.current,
			),
			search_key_providers: keyProviders.current,
		};
	}
	guard.current = async () => {
		await writer.flush();
		if (Object.keys(privateKeys.current).length) {
			if (!leave.current) {
				let resolve!: () => void, reject!: (error: Error) => void;
				const promise = new Promise<void>((yes, no) => {
					resolve = yes;
					reject = no;
				});
				leave.current = { promise, resolve, reject };
				setLeaving(true);
			}
			await leave.current.promise;
		}
	};
	const load = useCallback(
		async (fresh = false) => {
			const request = ++owner.current;
			setBusy(true);
			try {
				if (fresh) await guard.current?.();
				const next = await api<Metadata>("/api/defaults");
				if (!live.current || request !== owner.current) return;
				if (fresh) {
					writer.adopt({ id: newID(), revision: 0 });
					snapshot.current = {};
					setEdits({});
					setReview(null);
					setRebase(null);
					keyProviders.current = [];
					setKeyIntent([]);
				}
				receipt.current = next.receipt;
				controls.current = next.controls;
				setData(next);
				setError("");
			} catch (reason) {
				if (
					!(reason instanceof KeepEditing) &&
					live.current &&
					request === owner.current
				)
					setError(String(reason));
			} finally {
				if (live.current && request === owner.current) setBusy(false);
			}
		},
		[writer, guard, setError],
	);
	useEffect(() => {
		live.current = true;
		void load();
		try {
			const saved = readLibrarySubmission("defaults");
			unconfirmed.current = saved;
			setPending(saved);
		} catch (reason) {
			setRecoveryError(String(reason));
		}
		function protect(event: BeforeUnloadEvent) {
			if (
				writer.pending ||
				writer.failure ||
				Object.keys(privateKeys.current).length ||
				unconfirmed.current
			) {
				event.preventDefault();
				event.returnValue = "";
			}
		}
		window.addEventListener("beforeunload", protect);
		return () => {
			live.current = false;
			owner.current += 1;
			window.removeEventListener("beforeunload", protect);
		};
	}, [writer, load]);
	function change(section: string, key: string, value: Value) {
		if (section.startsWith("search-provider:") && key === "api_key") {
			const next = { ...privateKeys.current },
				provider = section.slice("search-provider:".length);
			if (value) next[provider] = String(value);
			else delete next[provider];
			privateKeys.current = next;
			setKeys(next);
			keyProviders.current = value
				? [...new Set([...keyProviders.current, provider])]
				: keyProviders.current.filter((name) => name !== provider);
			setKeyIntent(keyProviders.current);
		} else {
			snapshot.current = {
				...snapshot.current,
				[section]: { ...snapshot.current[section], [key]: value },
			};
			setEdits(snapshot.current);
		}
		version.current += 1;
		writer.queue(payload());
	}
	async function recover(id: string) {
		const request = ++owner.current;
		setBusy(true);
		try {
			await guard.current?.();
			const [saved, current] = await Promise.all([
				api<Draft>(`/api/drafts/${id}`),
				api<Metadata>("/api/defaults"),
			]);
			if (!live.current || request !== owner.current) return;
			if (
				saved.name !== "@defaults" ||
				saved.sections.length !== 1 ||
				saved.sections[0].section !== "defaults"
			)
				throw new Error(
					"This saved draft does not contain workstation defaults. Its contents were kept.",
				);
			const value = saved.sections[0].values as unknown as Payload;
			if (!value.receipt || !Array.isArray(value.sections))
				throw new Error(
					"This defaults draft is unreadable. Its saved contents were kept.",
				);
			if (
				(["revision", "path", "keys_path"] as const).some(
					(field) => value.receipt[field] !== current.receipt[field],
				)
			) {
				setRebase({ value, metadata: current });
				setError(
					"This draft uses older defaults. Its original saved edits are kept. Copy them into a new draft to review against the current defaults.",
				);
				return;
			}
			writer.adopt({ id: saved.id, revision: saved.revision });
			setRebase(null);
			receipt.current = current.receipt;
			controls.current = current.controls;
			setData(current);
			snapshot.current = Object.fromEntries(
				value.sections.map((form) => [form.section, form.values]),
			);
			setEdits(snapshot.current);
			setReview(null);
			keyProviders.current = value.search_key_providers;
			setKeyIntent(value.search_key_providers);
			setError(
				value.search_key_providers.length
					? "Replacement API keys are not stored in drafts. Reenter the selected keys before reviewing."
					: "",
			);
		} catch (reason) {
			if (
				!(reason instanceof KeepEditing) &&
				live.current &&
				request === owner.current
			)
				setError(String(reason));
		} finally {
			if (live.current && request === owner.current) setBusy(false);
		}
	}

	async function copyRebased() {
		if (!rebase) return;
		const request = ++owner.current;
		setBusy(true);
		try {
			await guard.current?.();
			if (!live.current || request !== owner.current) return;
			const available = flatten(rebase.metadata.controls);
			const sections = rebase.value.sections.map((section) => {
				const control = available.find((row) => row.id === section.section);
				if (
					!control ||
					Object.keys(section.values).some(
						(key) =>
							key !== "settings_revision" &&
							!control.fields.some((field) => field.key === key),
					)
				)
					throw new Error(
						"Some fields in this saved draft are no longer available. The original draft was kept; restore its provider or choices before copying it.",
					);
				return {
					...section,
					values: {
						...section.values,
						...(control.settings_revision
							? { settings_revision: control.settings_revision }
							: {}),
					},
				};
			});
			writer.adopt({ id: newID(), revision: 0 });
			receipt.current = rebase.metadata.receipt;
			controls.current = rebase.metadata.controls;
			setData(rebase.metadata);
			snapshot.current = Object.fromEntries(
				sections.map((section) => [section.section, section.values]),
			);
			setEdits(snapshot.current);
			keyProviders.current = rebase.value.search_key_providers;
			setKeyIntent(keyProviders.current);
			setReview(null);
			setRebase(null);
			setError("");
			writer.queue(payload());
		} catch (reason) {
			if (
				!(reason instanceof KeepEditing) &&
				live.current &&
				request === owner.current
			)
				setError(String(reason));
		} finally {
			if (live.current && request === owner.current) setBusy(false);
		}
	}
	async function preview() {
		const request = ++owner.current;
		setReviewing(true);
		try {
			writer.queue(payload());
			await writer.flush();
			const displayed = version.current;
			const next = await api<Review>("/api/defaults/review", {
				draft: writer.identity.id,
				revision: writer.identity.revision,
				...(Object.keys(privateKeys.current).length
					? { search_private: { ...privateKeys.current } }
					: {}),
			});
			if (!live.current || request !== owner.current) return;
			if (displayed !== version.current)
				throw new Error(
					"Your newer edits were kept. Review again to include them.",
				);
			setReview(next);
			setError("");
		} catch (reason) {
			if (live.current && request === owner.current) setError(String(reason));
		} finally {
			if (live.current && request === owner.current) setReviewing(false);
		}
	}
	async function apply(retry = false) {
		if (busy || recoveryError || (!review && !unconfirmed.current)) return;
		const request = ++owner.current;
		setBusy(true);
		try {
			let submission = unconfirmed.current;
			if (!submission) {
				if (!review) return;
				if (invocation.current?.review !== review.id)
					invocation.current = { review: review.id, id: newID() };
				submission = {
					title: "Save workstation defaults",
					body: {
						review: review.id,
						invocation: invocation.current.id,
						confirmation: "",
					},
				};
				saveLibrarySubmission(submission, "defaults");
				unconfirmed.current = submission;
				setPending(submission);
			}
			const job = await api<Job>("/api/defaults/apply", {
				review: submission.body.review,
				invocation: submission.body.invocation,
				...(!retry && Object.keys(privateKeys.current).length
					? { search_private: { ...privateKeys.current } }
					: {}),
			});
			if (
				job.kind !== "defaults" ||
				job.id !== submission.body.review ||
				job.invocation !== submission.body.invocation
			)
				throw new Error(
					"Factory did not confirm this exact defaults save. Check Jobs or retry its saved submission.",
				);
			clearLibrarySubmission(submission, "defaults");
			unconfirmed.current = null;
			if (!live.current || request !== owner.current) return;
			setPending(null);
			privateKeys.current = {};
			setKeys({});
			onJob(job);
		} catch (reason) {
			if (
				reason instanceof APIError &&
				reason.admission === "not-admitted" &&
				unconfirmed.current
			) {
				clearLibrarySubmission(unconfirmed.current, "defaults");
				unconfirmed.current = null;
				if (live.current && request === owner.current) setPending(null);
			}
			if (live.current && request === owner.current)
				setError(
					`${String(reason)} Your draft is kept. Check Jobs or retry the same submission; it will not repeat an admitted save.`,
				);
		} finally {
			if (live.current && request === owner.current) setBusy(false);
		}
	}
	async function discardDraft() {
		const request = ++owner.current;
		setBusy(true);
		try {
			if (!localDiscard) await writer.flush();
			if (!localDiscard && writer.identity.revision)
				await api(`/api/drafts/${writer.identity.id}/discard`, {
					revision: writer.identity.revision,
				});
			if (!live.current || request !== owner.current) return;
			setData(
				(previous) =>
					previous && {
						...previous,
						drafts: previous.drafts.filter(
							(row) => row.id !== writer.identity.id,
						),
					},
			);
			if (localDiscard) writer.discardLocal({ id: newID(), revision: 0 });
			else writer.adopt({ id: newID(), revision: 0 });
			snapshot.current = {};
			setEdits({});
			privateKeys.current = {};
			setKeys({});
			keyProviders.current = [];
			setKeyIntent([]);
			setDiscard(false);
			setRebase(null);
			setError("");
		} catch (reason) {
			if (live.current && request === owner.current) setError(String(reason));
		} finally {
			if (live.current && request === owner.current) setBusy(false);
		}
	}
	const display: Record<string, Values> = { ...edits };
	for (const [provider, key] of Object.entries(keys))
		display[`search-provider:${provider}`] = {
			...edits[`search-provider:${provider}`],
			api_key: key,
		};
	const areaLabel = data?.categories.find(
		(category) => category.id === area,
	)?.label;
	const forms = data
		? withSearchKeyForms(
				data.controls,
				changedForms(data.controls, edits),
				keyIntent,
			)
		: [];
	return (
		<div className="settings-page">
			<button
				type="button"
				className="breadcrumb"
				onClick={review ? () => setReview(null) : onBack}
				disabled={busy}
			>
				<ArrowLeft size={18} /> {review ? "Defaults" : "Sandboxes"}
			</button>
			<h1>{review ? "Review defaults" : "Defaults for new sandboxes"}</h1>
			<p className="subtitle">
				Reusable choices for future sandboxes. Existing sandboxes keep their
				settings.
			</p>
			{error ? (
				<p
					className="error action-error"
					role="alert"
					ref={errorRef}
					tabIndex={-1}
				>
					{error}
				</p>
			) : null}
			{recoveryError ? (
				<p className="error" role="alert">
					{recoveryError}
				</p>
			) : null}
			{rebase ? (
				<section className="notice" aria-label="Older defaults draft">
					<p>
						The original saved draft stays available. A new draft will use
						current defaults and require reentry of replacement API keys.
					</p>
					<button
						type="button"
						disabled={busy || reviewing || Boolean(pending)}
						onClick={() => void copyRebased()}
					>
						Copy saved edits into a new draft
					</button>
				</section>
			) : null}
			{pending ? (
				<section className="notice" aria-label="Unconfirmed defaults save">
					<p>
						The last save has not been confirmed. Check Jobs or retry its
						original submission.
					</p>
					<button
						type="button"
						disabled={busy}
						onClick={() => void apply(true)}
					>
						Check original save
					</button>
				</section>
			) : null}
			{saveError ? (
				<div className="error" role="alert">
					<span>{saveError} Your edits remain in this form.</span>
					<button type="button" onClick={() => writer.retry()}>
						Retry saving
					</button>
					<button type="button" onClick={() => writer.fork(newID())}>
						Save as new draft
					</button>
				</div>
			) : null}
			{keyIntent
				.filter((provider) => !keys[provider])
				.map((provider) => (
					<div className="notice" key={provider}>
						<span>
							Reenter the replacement key for{" "}
							{flatten(data?.controls || []).find(
								(row) => row.id === `search-provider:${provider}`,
							)?.label || provider}
							.
						</span>
						<button
							type="button"
							onClick={() => {
								keyProviders.current = keyProviders.current.filter(
									(name) => name !== provider,
								);
								setKeyIntent(keyProviders.current);
								version.current += 1;
								writer.queue(payload());
							}}
						>
							Cancel this key replacement
						</button>
					</div>
				))}
			{!data ? (
				<button type="button" disabled={busy} onClick={() => void load()}>
					{busy ? "Loading defaults…" : "Retry loading defaults"}
				</button>
			) : review ? (
				<div className="review-layout">
					<div className="review-table">
						<div className="review-row review-head">
							<span>Setting</span>
							<span>Current</span>
							<span>Proposed</span>
						</div>
						<ReviewRows groups={review.groups || []} />
					</div>
					<aside className="impact">
						<h2>What will happen</h2>
						{review.notes.map((note) => (
							<p key={note}>{note}</p>
						))}
					</aside>
				</div>
			) : (
				<div className="settings-layout">
					<nav className="settings-areas" aria-label="Defaults areas">
						<h2>Default settings</h2>
						{data.categories.map((category) => (
							<button
								type="button"
								key={category.id}
								ref={area === category.id ? keepAreaVisible : undefined}
								aria-current={area === category.id ? "page" : undefined}
								className={area === category.id ? "selected" : ""}
								onClick={() => setArea(category.id)}
							>
								{category.label}
							</button>
						))}
					</nav>
					<fieldset
						className="settings-form"
						disabled={busy || Boolean(pending) || Boolean(recoveryError)}
					>
						<h2>{areaLabel}</h2>
						<div className="settings-model-actions">
							<button
								type="button"
								disabled={reviewing}
								onClick={() => void load(true)}
							>
								New draft from current defaults
							</button>
							<p className="field-help">
								Your existing saved drafts stay available.
							</p>
						</div>
						{data.drafts.length ? (
							<details className="saved-drafts">
								<summary>Saved defaults drafts ({data.drafts.length})</summary>
								{data.drafts.map((draft) => (
									<div key={draft.id} data-draft-id={draft.id}>
										<span>
											{new Date(draft.updated * 1000).toLocaleString()}
										</span>
										<button
											type="button"
											disabled={reviewing}
											onClick={() => void recover(draft.id)}
										>
											Resume draft
										</button>
									</div>
								))}
							</details>
						) : null}
						{data.controls
							.filter((control) => control.category === area)
							.map((control) => (
								<ControlFields
									showHeading={control.label !== areaLabel}
									key={control.id}
									control={control}
									edits={display}
									onChange={change}
								/>
							))}
					</fieldset>
				</div>
			)}
			{data ? (
				<footer className="draft-footer" ref={footer}>
					<div className="draft-summary">
						<strong>
							{forms.length
								? `${forms.length} ${forms.length === 1 ? "section" : "sections"} changed`
								: "No changes"}
						</strong>
						<span role="status">
							{saving ? (
								<>
									<LoaderCircle size={16} className="spin" /> Saving draft…
								</>
							) : Object.keys(keys).length ? (
								"API keys remain only in this tab"
							) : saveError ? (
								"Draft save needs attention"
							) : identity.revision ? (
								"Draft saved on this computer"
							) : (
								"Public edits are saved on this computer"
							)}
						</span>
					</div>
					{review ? (
						<>
							<button
								type="button"
								disabled={busy}
								onClick={() => setReview(null)}
							>
								Back to editing
							</button>
							<button
								type="button"
								className="primary"
								disabled={busy || Boolean(pending) || Boolean(recoveryError)}
								onClick={() => void apply()}
							>
								Save defaults
							</button>
						</>
					) : (
						<>
							<button
								type="button"
								disabled={
									busy ||
									reviewing ||
									saving ||
									!forms.length ||
									Boolean(pending)
								}
								onClick={() => {
									setLocalDiscard(Boolean(writer.failure));
									setDiscard(true);
								}}
							>
								Discard draft
							</button>
							<button
								type="button"
								className="primary"
								disabled={
									busy ||
									reviewing ||
									saving ||
									!forms.length ||
									Boolean(saveError) ||
									Boolean(pending) ||
									Boolean(recoveryError)
								}
								onClick={() => void preview()}
							>
								{reviewing ? "Preparing review…" : "Review defaults"}
							</button>
						</>
					)}
				</footer>
			) : null}
			{discard ? (
				<DiscardDialog
					localOnly={localDiscard}
					name="new sandboxes"
					kind="defaults"
					busy={busy}
					error={error}
					hasPrivatePassword={Object.keys(keys).length > 0}
					onCancel={() => setDiscard(false)}
					onDiscard={() => void discardDraft()}
				/>
			) : null}
			{leaving ? (
				<LeavePasswords
					description="Entered search keys will be cleared from this form. Your saved public defaults draft is kept so you can reenter the keys later."
					onKeep={() => {
						const current = leave.current;
						leave.current = null;
						setLeaving(false);
						current?.reject(new KeepEditing());
					}}
					onLeave={() => {
						privateKeys.current = {};
						setKeys({});
						const current = leave.current;
						leave.current = null;
						setLeaving(false);
						current?.resolve();
					}}
				/>
			) : null}
		</div>
	);
}
