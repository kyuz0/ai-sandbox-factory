import { ArrowLeft, Plus, RefreshCw } from "lucide-react";
import {
	type RefObject,
	useCallback,
	useEffect,
	useRef,
	useState,
} from "react";
import { ActionMenu } from "./ActionMenu";
import { api, type LibrarySubmission, newID } from "./api";
import { CollectionTable } from "./CollectionTable";
import { DraftQueue } from "./draftQueue";
import { ControlFields } from "./Fields";
import { DiscardDialog } from "./SettingsView";
import type { Control, Draft, Job, SettingsRow, Value, Values } from "./types";
import { useFooterSpace } from "./useFooterSpace";

interface AWSValues extends Values {
	kind: "aws";
	action: "save" | "apply";
	key: string;
	baseline: string;
	name: string;
	profile: string;
	role: string;
	region: string;
	grants: SettingsRow[];
	targets: string[];
}
interface Profile {
	id: string;
	values: AWSValues;
	pending: string[];
}
interface Metadata {
	assignment_errors: { name: string; error: string }[];
	control: Control;
	profiles: Profile[];
	drafts: { id: string; revision: number; label: string }[];
}
interface Grant {
	Action: string | string[];
	Resource: string | string[];
}
interface Access {
	profile_name?: string;
	profile: string;
	role: string;
	region: string;
	grants: Grant[];
}
interface Review {
	id: string;
	title: string;
	values: AWSValues;
	before: Access | null;
	after: Access;
	targets: { name: string; notes: string[] }[];
	notes: string[];
	kept: string[];
}
const initial = (): AWSValues => ({
	kind: "aws",
	action: "save",
	key: "",
	baseline: "",
	name: "",
	profile: "",
	role: "",
	region: "",
	grants: [],
	targets: [],
});
const members = (value: string | string[]) =>
	Array.isArray(value) ? value : [value];
function AccessSummary({ value }: { value: Access }) {
	return (
		<dl className="creation-summary">
			<div>
				<dt>Host AWS profile</dt>
				<dd>{value.profile}</dd>
			</div>
			<div>
				<dt>IAM role</dt>
				<dd>{value.role}</dd>
			</div>
			<div>
				<dt>Region</dt>
				<dd>{value.region}</dd>
			</div>
			<div>
				<dt>Allowed actions and resources</dt>
				<dd>
					<ul>
						{[
							...new Set(
								value.grants.map(
									(grant) =>
										`${members(grant.Action).join(", ")} · ${members(grant.Resource).join(", ")}`,
								),
							),
						].map((grant) => (
							<li key={grant}>{grant}</li>
						))}
					</ul>
				</dd>
			</div>
		</dl>
	);
}

export function AWSLibraryView({
	guard,
	onJob,
	onJobs,
	submitLibrary,
	pendingSubmission,
}: {
	guard: RefObject<(() => Promise<void>) | null>;
	onJob: (job: Job) => void;
	onJobs: () => void;
	submitLibrary: (
		body: LibrarySubmission["body"],
		title: string,
	) => Promise<Job>;
	pendingSubmission: LibrarySubmission | null;
}) {
	const [data, setData] = useState<Metadata | null>(null);
	const [values, setValues] = useState(initial);
	const snapshot = useRef(values);
	const [identity, setIdentity] = useState({ id: newID(), revision: 0 });
	const [editing, setEditing] = useState(false);
	const [review, setReview] = useState<Review | null>(null);
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState("");
	const [metadataError, setMetadataError] = useState("");
	const [loading, setLoading] = useState(false);
	const [saveError, setSaveError] = useState("");
	const [saving, setSaving] = useState(false);
	const [discard, setDiscard] = useState(false);
	const live = useRef(true);
	const choice = useRef(0);
	const activity = useRef(0);
	const metadataRequest = useRef(0);
	const invocation = useRef(newID());
	const unconfirmed = pendingSubmission?.body.invocation === invocation.current;
	const footer = useFooterSpace(editing);
	const queue = useRef<DraftQueue | null>(null);
	if (!queue.current)
		queue.current = new DraftQueue(
			identity,
			(id, sections) =>
				api<Draft>("/api/library/draft", { ...id, values: sections[0].values }),
			(status) => {
				if (live.current) {
					setIdentity(status.identity);
					setSaving(status.saving);
					setSaveError(status.error);
				}
			},
		);
	const writer = queue.current;
	const flush = useCallback(async () => {
		choice.current += 1;
		await writer.flush();
	}, [writer]);
	guard.current = flush;
	const refresh = useCallback(async () => {
		const owner = ++metadataRequest.current;
		setLoading(true);
		try {
			const result = await api<Metadata>("/api/library/aws");
			if (live.current && owner === metadataRequest.current) {
				setData(result);
				setMetadataError("");
			}
		} catch (reason) {
			if (live.current && owner === metadataRequest.current)
				setMetadataError(String(reason));
		} finally {
			if (live.current && owner === metadataRequest.current) setLoading(false);
		}
	}, []);
	useEffect(() => {
		live.current = true;
		void refresh();
		const protect = (event: BeforeUnloadEvent) => {
			if (writer.pending || writer.failure) {
				event.preventDefault();
				event.returnValue = "";
			}
		};
		window.addEventListener("beforeunload", protect);
		return () => {
			live.current = false;
			choice.current++;
			metadataRequest.current++;
			if (guard.current === flush) guard.current = null;
			window.removeEventListener("beforeunload", protect);
		};
	}, [refresh, guard, flush, writer]);
	function change(key: string, value: Value) {
		choice.current += 1;
		const next = { ...snapshot.current, [key]: value };
		snapshot.current = next;
		setValues(next);
		setReview(null);
		writer.queue([{ section: "library", values: next }]);
	}
	function adopt(next: AWSValues, saved?: Draft) {
		writer.adopt(
			saved
				? { id: saved.id, revision: saved.revision }
				: { id: newID(), revision: 0 },
		);
		snapshot.current = next;
		setValues(next);
		setEditing(true);
		setReview(null);
		invocation.current = newID();
	}
	async function open(next: AWSValues, saved?: Draft) {
		const owner = ++choice.current;
		const task = ++activity.current;
		setBusy(true);
		setError("");
		try {
			await writer.flush();
			if (!live.current || owner !== choice.current) return;
			adopt(next, saved);
		} catch (reason) {
			if (live.current && owner === choice.current) setError(String(reason));
		} finally {
			if (live.current && task === activity.current) setBusy(false);
		}
	}
	async function recover(id: string) {
		const owner = ++choice.current;
		const task = ++activity.current;
		setBusy(true);
		setError("");
		try {
			await writer.flush();
			const saved = await api<Draft>(`/api/drafts/${id}`);
			if (!live.current || owner !== choice.current) return;
			if (
				saved.name !== "@library" ||
				saved.sections.length !== 1 ||
				saved.sections[0].section !== "library" ||
				saved.sections[0].values.kind !== "aws"
			)
				throw new Error(
					"Choose a listed AWS Library draft. The saved item is kept.",
				);
			adopt(saved.sections[0].values as AWSValues, saved);
		} catch (reason) {
			if (live.current && owner === choice.current) setError(String(reason));
		} finally {
			if (live.current && task === activity.current) setBusy(false);
		}
	}
	async function back() {
		const owner = ++choice.current;
		const task = ++activity.current;
		setBusy(true);
		try {
			await writer.flush();
			if (live.current && owner === choice.current) {
				setEditing(false);
				setReview(null);
				await refresh();
			}
		} catch (reason) {
			if (live.current && owner === choice.current) setError(String(reason));
		} finally {
			if (live.current && task === activity.current) setBusy(false);
		}
	}
	async function preview() {
		const owner = ++choice.current;
		const task = ++activity.current;
		setBusy(true);
		setError("");
		try {
			if (!writer.identity.revision)
				writer.queue([{ section: "library", values: snapshot.current }]);
			await writer.flush();
			const result = await api<Review>("/api/library/review", {
				draft: writer.identity.id,
				revision: writer.identity.revision,
			});
			if (live.current && owner === choice.current) {
				setReview(result);
				invocation.current = newID();
			}
		} catch (reason) {
			if (live.current && owner === choice.current) setError(String(reason));
		} finally {
			if (live.current && task === activity.current) setBusy(false);
		}
	}
	async function apply() {
		if (!review || busy) return;
		const owner = choice.current;
		const task = ++activity.current;
		setBusy(true);
		setError("");
		try {
			const result = await submitLibrary(
				{ review: review.id, invocation: invocation.current, confirmation: "" },
				review.title,
			);
			if (live.current && owner === choice.current) onJob(result);
		} catch (reason) {
			if (live.current && owner === choice.current) setError(String(reason));
		} finally {
			if (live.current && task === activity.current) setBusy(false);
		}
	}
	async function removeDraft() {
		const owner = ++choice.current;
		const task = ++activity.current;
		setBusy(true);
		setError("");
		try {
			await writer.flush();
			if (writer.identity.revision)
				await api(`/api/drafts/${writer.identity.id}/discard`, {
					revision: writer.identity.revision,
				});
			if (live.current && owner === choice.current) {
				writer.adopt({ id: newID(), revision: 0 });
				setDiscard(false);
				setEditing(false);
				await refresh();
			}
		} catch (reason) {
			if (live.current && owner === choice.current) setError(String(reason));
		} finally {
			if (live.current && task === activity.current) setBusy(false);
		}
	}
	const selected = data?.profiles.find((row) => row.id === values.key);
	const targets = [
		...new Set([...(selected?.pending || []), ...values.targets]),
	];
	return (
		<div className="library-view aws-library">
			{data?.assignment_errors.length ? (
				<section className="notice">
					<h3>Some sandbox assignments could not be read</h3>
					{data.assignment_errors.map((warning) => (
						<p key={warning.name}>
							{warning.name}: {warning.error}
						</p>
					))}
				</section>
			) : null}
			{metadataError ? (
				<p role="alert" className="error">
					{metadataError}
				</p>
			) : null}
			{error ? (
				<p role="alert" className="error">
					{error}
				</p>
			) : null}
			{saveError ? (
				<p role="alert" className="error">
					Your draft is kept in this tab. {saveError}{" "}
					<button type="button" onClick={() => writer.retry()}>
						Retry saving
					</button>
				</p>
			) : null}
			{!editing ? (
				<>
					<div className="library-toolbar">
						<h2>AWS access profiles</h2>
						<button
							type="button"
							disabled={busy || loading}
							onClick={() => void refresh()}
						>
							<RefreshCw size={18} /> Refresh profiles
						</button>
						<button
							type="button"
							className="primary"
							disabled={busy || !data}
							onClick={() => void open(initial())}
						>
							<Plus size={18} /> New AWS profile…
						</button>
					</div>
					<p className="quiet">
						Save an IAM role and its allowed actions to reuse in sandboxes. Your
						AWS sign-in stays on this computer. Saving an edit keeps existing
						sandbox grants until you choose to apply it.
					</p>
					{loading ? <p role="status">Reading AWS profiles…</p> : null}
					{data?.drafts.length ? (
						<details className="form-section">
							<summary>Saved AWS profile drafts</summary>
							<CollectionTable
								label="AWS profile drafts"
								columnLabels={{
									name: "Draft",
									description: "Reference",
									version: "Revision",
								}}
								searchHint="Draft name or reference…"
								rows={data.drafts.map((draft) => ({
									id: draft.id,
									name: draft.label,
									description: draft.id.slice(0, 12),
									version: `r${draft.revision}`,
									details: [
										["Draft reference", draft.id],
										["Revision", String(draft.revision)],
									],
									actions: (
										<button
											type="button"
											aria-label={draft.label}
											disabled={busy}
											onClick={() => void recover(draft.id)}
										>
											Resume
										</button>
									),
								}))}
							/>
						</details>
					) : null}
					{data ? (
						<CollectionTable
							label="AWS profiles"
							columnLabels={{
								name: "Name",
								description: "Host AWS profile",
								version: "Region",
							}}
							searchHint="Name, AWS profile, role or region…"
							emptyMessage="No AWS access profiles saved. Create one to reuse its grants."
							rows={data.profiles.map((row) => ({
								id: row.id,
								name: row.values.name,
								description: row.values.profile,
								version: row.values.region,
								details: [
									["Host AWS profile", row.values.profile],
									["IAM role", row.values.role],
									["Region", row.values.region],
									[
										"Allowed actions and resources",
										row.values.grants
											.map((grant) => `${grant.action} · ${grant.resource}`)
											.join("\n"),
									],
									["Pending sandbox updates", row.pending.join("\n") || "None"],
								],
								actions: (
									<ActionMenu
										name={row.values.name}
										disabled={busy || loading || Boolean(metadataError)}
										actions={[
											{
												label: `Edit ${row.values.name}…`,
												onSelect: () => void open(row.values),
											},
											{
												label: `Duplicate ${row.values.name}…`,
												onSelect: () =>
													void open({
														...row.values,
														key: "",
														baseline: "",
														name: `${row.values.name} copy`,
													}),
											},
											...(row.pending.length
												? [
														{
															label: `Apply saved update · ${row.pending.length} ${row.pending.length === 1 ? "sandbox" : "sandboxes"}…`,
															onSelect: () =>
																void open({
																	...row.values,
																	action: "apply",
																	targets: [],
																}),
														},
													]
												: []),
										]}
									/>
								),
							}))}
						/>
					) : null}
				</>
			) : (
				<div className="settings-page creation-detail library-detail">
					<button type="button" disabled={busy} onClick={() => void back()}>
						<ArrowLeft size={18} /> All AWS profiles
					</button>
					<h2>
						{review
							? "Review AWS changes"
							: values.action === "apply"
								? "Apply saved AWS update"
								: values.key
									? "Edit AWS access profile"
									: "New AWS access profile"}
					</h2>
					{review ? (
						<>
							<section className="form-section">
								<h3>{review.title}</h3>
								{review.before && values.action === "save" ? (
									<details>
										<summary>Current saved profile</summary>
										<AccessSummary value={review.before} />
									</details>
								) : null}
								<h4>
									{values.action === "apply"
										? "Saved grant to apply"
										: "Profile to save"}
								</h4>
								<AccessSummary value={review.after} />
							</section>
							{review.targets.length ? (
								<section className="form-section">
									<h3>Selected sandboxes</h3>
									{review.targets.map((target) => (
										<div key={target.name}>
											<h4>{target.name}</h4>
											{target.notes.map((note) => (
												<p key={note}>{note}</p>
											))}
										</div>
									))}
								</section>
							) : null}
							<section className="form-section">
								<h3>What happens</h3>
								{review.notes.map((note) => (
									<p key={note}>{note}</p>
								))}
								{review.kept.map((note) => (
									<p key={note}>{note}</p>
								))}
							</section>
						</>
					) : (
						<fieldset disabled={busy || unconfirmed} className="form-section">
							{values.action === "save" && data ? (
								<ControlFields
									control={data.control}
									edits={{ [data.control.id]: values }}
									onChange={(_section, key, value) => change(key, value)}
								/>
							) : (
								<>
									<h3>{values.name}</h3>
									<p>
										{values.profile} · {values.region}
									</p>
									<p>{values.role}</p>
									<fieldset className="multi-field">
										<legend>Sandbox selection</legend>
										<button
											type="button"
											disabled={loading}
											onClick={() => void refresh()}
										>
											Refresh assignments
										</button>
										<p className="field-help">
											{values.targets.length} selected
										</p>
										<div className="group-actions">
											<button
												type="button"
												onClick={() =>
													change("targets", selected?.pending || [])
												}
											>
												Select all
											</button>
											<button
												type="button"
												onClick={() => change("targets", [])}
											>
												Clear all
											</button>
										</div>
										{targets.map((name) => (
											<label className="check-choice" key={name}>
												<input
													type="checkbox"
													checked={values.targets.includes(name)}
													onChange={(event) =>
														change(
															"targets",
															event.target.checked
																? [...values.targets, name]
																: values.targets.filter(
																		(value) => value !== name,
																	),
														)
													}
												/>
												<span>
													{name}
													{!selected?.pending.includes(name)
														? " · no longer listed for this update"
														: ""}
												</span>
											</label>
										))}
										{!selected?.pending.length ? (
											<p>
												No pending assignments are currently listed. Refresh
												profiles before applying this draft.
											</p>
										) : null}
									</fieldset>
								</>
							)}
						</fieldset>
					)}
					<footer className="draft-footer lifecycle-actions" ref={footer}>
						<div className="draft-summary">
							<span>
								{saving
									? "Saving…"
									: identity.revision
										? "Draft saved on this computer"
										: "Edits are saved as you type."}
							</span>
						</div>
						{review ? (
							<>
								<button
									type="button"
									disabled={busy || unconfirmed}
									onClick={() => setReview(null)}
								>
									Back to editing
								</button>
								<button
									type="button"
									className="primary"
									disabled={busy}
									onClick={() => void apply()}
								>
									{busy
										? "Submitting…"
										: unconfirmed
											? "Retry exact submission"
											: values.action === "apply"
												? "Apply to selected sandboxes"
												: "Save profile"}
								</button>
							</>
						) : (
							<>
								<button
									type="button"
									disabled={busy}
									onClick={() => setDiscard(true)}
								>
									Discard this draft…
								</button>
								<button
									type="button"
									className="primary"
									disabled={busy}
									onClick={() => void preview()}
								>
									{busy ? "Reviewing…" : "Review AWS changes"}
								</button>
							</>
						)}
						{unconfirmed ? (
							<button type="button" onClick={onJobs}>
								Check Jobs
							</button>
						) : null}
					</footer>
					{discard ? (
						<DiscardDialog
							name={values.name || "this AWS profile"}
							kind="library"
							busy={busy}
							error={error}
							onCancel={() => setDiscard(false)}
							onDiscard={() => void removeDraft()}
						/>
					) : null}
				</div>
			)}
		</div>
	);
}
