import { ArrowLeft, LoaderCircle } from "lucide-react";
import { type RefObject, useEffect, useRef, useState } from "react";
import {
	APIError,
	api,
	type CreationSubmission,
	clearCreationSubmission,
	newID,
	readCreationSubmission,
	saveCreationSubmission,
} from "./api";
import { DraftQueue } from "./draftQueue";
import { ControlFields } from "./Fields";
import { groupSummary } from "./forms";
import { DiscardDialog } from "./SettingsView";
import { orderCreationGroups } from "./settingsCategories";
import type { Control, Draft, Field, Job, Values } from "./types";
import { useFooterSpace } from "./useFooterSpace";

interface Profile {
	id: string;
	label: string;
	agents: string[];
}
interface Metadata {
	values: Values;
	profiles: Profile[];
	agents: [string, string][];
	drafts: { id: string; revision: number; label: string; source: string }[];
	prompt?: Control;
}
interface Review {
	id: string;
	name: string;
	groups: { label: string; rows: { label: string; value: string }[] }[];
	notes: string[];
}

async function choices(source: string): Promise<Metadata> {
	if (!source) return api<Metadata>("/api/creation");
	const copied = await api<Metadata & { profile: Profile }>(
		"/api/creation/template",
		{ source },
	);
	return {
		...copied,
		profiles: [
			...copied.profiles.filter((p) => p.id !== copied.profile.id),
			copied.profile,
		],
	};
}

export function CreationView({
	source,
	guard,
	onBack,
	onJob,
}: {
	source: string;
	guard: RefObject<(() => Promise<void>) | null>;
	onBack: () => void;
	onJob: (job: Job) => void;
}) {
	const [metadata, setMetadata] = useState<Metadata | null>(null);
	const [values, setValues] = useState<Values>({});
	const snapshot = useRef<Values>({});
	const initialValues = useRef<Values>({});
	const [identity, setIdentity] = useState({ id: newID(), revision: 0 });
	const [saving, setSaving] = useState(false);
	const [saveError, setSaveError] = useState("");
	const [error, setError] = useState("");
	const [busy, setBusy] = useState(false);
	const [review, setReview] = useState<Review | null>(null);
	const [submission, setSubmission] = useState<CreationSubmission | null>(null);
	const [stale, setStale] = useState(false);
	const [sourceIssue, setSourceIssue] = useState("");
	const admissionPending = useRef(false);
	const [discard, setDiscard] = useState(false);
	const [expanded, setExpanded] = useState<Record<string, boolean>>({
		identity: true,
		folders: true,
		"primary-sign-in": true,
	});
	const invocation = useRef(newID());
	const live = useRef(true);
	const footer = useFooterSpace();
	const queue = useRef<DraftQueue | null>(null);
	if (!queue.current)
		queue.current = new DraftQueue(
			identity,
			(id, sections) =>
				api<Draft>("/api/creation/draft", {
					...id,
					values: sections[0].values,
				}),
			(status) => {
				if (live.current) {
					setIdentity(status.identity);
					setSaving(status.saving);
					setSaveError(status.error);
				}
			},
		);
	const writer = queue.current;
	guard.current = () => writer.flush();
	useEffect(() => {
		live.current = true;
		let active = true;
		try {
			const prior = readCreationSubmission();
			setSubmission(prior);
			admissionPending.current = !!prior;
		} catch (reason) {
			setError(String(reason));
		}
		void choices(source)
			.then((data) => {
				if (!active) return;
				setMetadata(data);
				const initial = data.values;
				snapshot.current = initial;
				initialValues.current = initial;
				setValues(initial);
			})
			.catch((reason) => {
				if (active) setError(String(reason));
			});
		function protect(event: BeforeUnloadEvent) {
			if (writer.pending || writer.failure || admissionPending.current) {
				event.preventDefault();
				event.returnValue = "";
			}
		}
		window.addEventListener("beforeunload", protect);
		return () => {
			active = false;
			live.current = false;
			window.removeEventListener("beforeunload", protect);
		};
	}, [source, writer]);
	function change(key: string, value: Values[string]) {
		const next = { ...snapshot.current, [key]: value };
		snapshot.current = next;
		setValues(next);
		writer.queue([{ section: "creation", values: next }]);
	}
	async function recover(id: string) {
		setBusy(true);
		setError("");
		try {
			await writer.flush();
			const saved = await api<Draft>(`/api/drafts/${id}`);
			if (!live.current) return;
			if (
				saved.name !== "@creation" ||
				saved.sections.length !== 1 ||
				saved.sections[0].section !== "creation"
			)
				throw new Error(
					"This saved item does not contain a creation form. Its contents are kept; choose an available creation draft.",
				);
			const savedValues = saved.sections[0].values;
			const savedSource = String(savedValues.source || "");
			let fresh: Metadata;
			let issue = "";
			try {
				fresh = await choices(savedSource);
				if (
					savedSource &&
					(fresh.values.source_instance !== savedValues.source_instance ||
						fresh.values.source_revision !== savedValues.source_revision)
				)
					throw new Error(
						"The saved source sandbox or its applied settings changed.",
					);
			} catch (reason) {
				if (!savedSource || !metadata) throw reason;
				// Identity choices and the draft index are shared. The selected
				// profile and prompt descriptors belong to the exact source.
				fresh = {
					agents: metadata.agents,
					drafts: metadata.drafts,
					values: savedValues,
					profiles: [],
				};
				issue = `Could not verify the saved Copy source ${savedSource}. ${reason} Your public edits are kept. Restore the original source to review this copy.`;
			}
			if (!live.current) return;
			setMetadata(fresh);
			setSourceIssue(issue);
			initialValues.current = fresh.values;
			setStale(
				!savedSource &&
					savedValues.defaults_receipt !== fresh.values.defaults_receipt,
			);
			writer.adopt({ id: saved.id, revision: saved.revision });
			snapshot.current = savedValues;
			setValues(snapshot.current);
		} catch (reason) {
			if (live.current) setError(String(reason));
		} finally {
			if (live.current) setBusy(false);
		}
	}
	async function cloneDraft() {
		setBusy(true);
		setError("");
		try {
			await writer.flush();
			const fresh = await choices("");
			if (!live.current) return;
			const next = {
				...fresh.values,
				...snapshot.current,
				defaults_receipt: fresh.values.defaults_receipt,
			};
			writer.adopt({ id: newID(), revision: 0 });
			snapshot.current = next;
			initialValues.current = fresh.values;
			setValues(next);
			setMetadata(fresh);
			setStale(false);
			writer.queue([{ section: "creation", values: next }]);
			await writer.flush();
		} catch (reason) {
			if (live.current) setError(String(reason));
		} finally {
			if (live.current) setBusy(false);
		}
	}
	async function preview() {
		setBusy(true);
		setError("");
		try {
			if (writer.identity.revision === 0)
				writer.queue([{ section: "creation", values: snapshot.current }]);
			await writer.flush();
			const next = await api<Review>("/api/creation/review", {
				draft: writer.identity.id,
				revision: writer.identity.revision,
			});
			if (live.current) {
				setReview(next);
				invocation.current = newID();
			}
		} catch (reason) {
			if (live.current) {
				setError(String(reason));
				if (reason instanceof APIError && !snapshot.current.source) {
					// Distinguish a changed baseline from an ordinary validation error,
					// including changes since opening this form.
					try {
						const fresh = await choices("");
						if (live.current)
							setStale(
								snapshot.current.defaults_receipt !==
									fresh.values.defaults_receipt,
							);
					} catch {
						// Keep the original review diagnostic and draft.
					}
				}
			}
		} finally {
			if (live.current) setBusy(false);
		}
	}
	async function discardDraft() {
		setBusy(true);
		setError("");
		try {
			await writer.flush();
			const previous = writer.identity.id;
			if (writer.identity.revision)
				await api(`/api/drafts/${previous}/discard`, {
					revision: writer.identity.revision,
				});
			if (!live.current) return;
			writer.adopt({ id: newID(), revision: 0 });
			if (sourceIssue) {
				setDiscard(false);
				onBack();
				return;
			}
			snapshot.current = initialValues.current;
			setValues(initialValues.current);
			setStale(false);
			setMetadata((data) =>
				data
					? {
							...data,
							drafts: data.drafts.filter((draft) => draft.id !== previous),
						}
					: data,
			);
			setDiscard(false);
		} catch (reason) {
			if (live.current) setError(String(reason));
		} finally {
			if (live.current) setBusy(false);
		}
	}
	async function apply() {
		const exact =
			submission ||
			(review && {
				name: review.name,
				body: { review: review.id, invocation: invocation.current },
			});
		if (!exact) return;
		setBusy(true);
		setError("");
		try {
			saveCreationSubmission(exact);
		} catch (reason) {
			setError(
				`Could not save the creation receipt. ${reason} Your review and draft are kept.`,
			);
			setBusy(false);
			return;
		}
		setSubmission(exact);
		admissionPending.current = true;
		try {
			const job = await api<Job>("/api/creation/apply", exact.body);
			if (
				job.id !== exact.body.review ||
				job.invocation !== exact.body.invocation ||
				job.name !== exact.name ||
				job.kind !== "creation"
			)
				throw new Error(
					"Factory returned a different job. Check Jobs before retrying this submission.",
				);
			clearCreationSubmission(exact);
			admissionPending.current = false;
			if (live.current) {
				setSubmission(null);
				onJob(job);
			}
		} catch (reason) {
			let detail = String(reason);
			if (reason instanceof APIError && reason.admission === "not-admitted") {
				try {
					clearCreationSubmission(exact);
					admissionPending.current = false;
					if (live.current) setSubmission(null);
				} catch (storageError) {
					detail = String(storageError);
				}
			}
			if (live.current)
				setError(
					`${detail} Check Jobs or retry this exact submission. Creation is never repeated automatically.`,
				);
		} finally {
			if (live.current) setBusy(false);
		}
	}
	const text = (key: string, label: string, help?: string): Field => ({
		key,
		label,
		type: "text",
		value: values[key] ?? "",
		help,
		...(key === "workspace" ? { browse: {} } : {}),
	});
	const select = (
		key: string,
		label: string,
		choices: [string, string][],
	): Field => ({
		key,
		label,
		type: "select",
		value: values[key] ?? "",
		choices: choices.some((choice) => choice[1] === (values[key] ?? ""))
			? choices
			: [
					[
						values[key] ? `Saved selection: ${values[key]}` : "Choose…",
						String(values[key] ?? ""),
					],
					...choices,
				],
	});
	const sourceGroups: {
		id: string;
		label: string;
		fields: Field[];
		description?: string;
		prompt_previews?: Control["prompt_previews"];
	}[] = metadata
		? [
				{
					id: "identity",
					label: "Sandbox",
					fields: [
						text("name", "Sandbox name"),
						select(
							"primary_agent",
							"Coding agent",
							metadata.agents.map(([id, label]) => [label, id]),
						),
					],
				},
				...(values.primary_agent !== "pi"
					? [
							{
								id: "primary-sign-in",
								label: "Sign-in",
								fields: [
									select("primary_auth", "Sign-in", [
										["Sign in separately", "login"],
										["Copy sign-in from this computer", "copy"],
									]),
								],
							},
						]
					: []),
				{
					id: "folders",
					label: "Folders",
					fields: [
						text(
							"workspace",
							"Workspace folder",
							"Enter an existing project folder on this computer. Its files are kept when you delete the sandbox.",
						),
						{
							...text(
								"working_directory",
								"Starting directory",
								"Relative to the workspace. Leave empty to use its root.",
							),
							...(values.workspace
								? { browse: { within: String(values.workspace) } }
								: {}),
						},
						{
							key: "extra_folders",
							label: "Additional host folders",
							type: "rows",
							row_kind: "folders",
							value: values.extra_folders ?? [],
							help: "Mounted separately under /mnt. New grants are read-only; choose read and write only when needed.",
						} as Field,
					],
				},
				{
					id: "resources",
					label: "Resources & environment",
					fields: [
						select(
							"profile",
							"Container profile",
							[
								...metadata.profiles,
								...(!metadata.profiles.some((p) => p.id === values.profile) &&
								values.profile
									? [
											{
												id: String(values.profile),
												label: `Saved selection: ${values.profile}`,
												agents: [],
											},
										]
									: []),
							]
								.filter(
									(p) =>
										p.id === values.profile ||
										p.agents.includes(String(values.primary_agent)),
								)
								.map((p) => [p.label, p.id]),
						),
						text(
							"memory",
							"Memory limit",
							"For example, 8g. Leave empty for no explicit limit.",
						),
						select("engine", "Container engine", [
							["Podman", "podman"],
							["Docker", "docker"],
							["Automatic", "auto"],
						]),
						select("image_source", "Image setup", [
							["Tested prebuilt images", "prebuilt"],
							["Build locally", "local"],
						]),
						{
							...text(
								"env_file",
								"Environment file on this computer",
								"Optional literal UPPERCASE_NAME=value entries. Values are not shown in review or copied from another sandbox.",
							),
							browse: { mode: "file" },
						} as Field,
						...(values.primary_agent === "pi"
							? [
									{
										...text(
											"pi_config",
											"Pi settings folder on this computer",
											"Optional folder used to seed a new private Pi home. Leave empty for a fresh home; copying a sandbox does not reuse this path.",
										),
										browse: {},
									},
								]
							: []),
					],
				},
				{
					id: "network-settings",
					label: "Network",
					fields: [
						select("network", "Network mode", [
							["Restricted", "allowlist"],
							["Unrestricted", "unrestricted"],
						]),
					],
				},
				{
					id: "editor-settings",
					label: "Editor",
					fields: [
						select("editor", "Editor", [
							["Browser editor", "browser"],
							["Terminal", "pi"],
						]),
						{
							key: "allow_uploads",
							label: "Allow file uploads",
							type: "checkbox",
							value: values.allow_uploads ?? false,
							visible_when: { editor: "browser" },
						} as Field,
					],
				},
				{
					id: values.primary_agent === "pi" ? "agent-tools" : "primary-browser",
					label: "Browser",
					fields: [
						{
							key: "browser",
							label: "Browser tools",
							type: "checkbox",
							value: values.browser ?? false,
						} as Field,
					],
				},
				...(values.primary_agent === "pi" || values.local_model_ports
					? [
							{
								id: "models",
								label: "Models",
								fields: [
									text(
										"local_model_ports",
										"Host-local model ports",
										"For example, 8000 or 8081,13305. You can configure hosted providers in Settings after creation.",
									),
								],
							},
						]
					: []),
				...(metadata.prompt
					? [{ ...metadata.prompt, id: "system-prompt" }]
					: []),
			]
		: [];
	const groups = orderCreationGroups(
		sourceGroups,
		String(values.primary_agent || "pi"),
	);
	return (
		<div className="settings-page creation-detail">
			<button
				type="button"
				className="breadcrumb"
				disabled={busy}
				onClick={onBack}
			>
				<ArrowLeft size={20} /> Sandboxes
			</button>
			<h1>
				{submission && !review
					? "Check creation submission"
					: review
						? "Review new sandbox"
						: values.source
							? "Copy sandbox settings"
							: "New sandbox"}
			</h1>
			<p className="subtitle">
				{submission && !review
					? `Factory may already be creating ${submission.name}. Retry the saved submission to open its job.`
					: review
						? "Check every section below, then create this sandbox. Your draft is kept."
						: values.source
							? `Copying settings from ${values.source}. Choose a new name and workspace. Private home files, saved chats and credentials are not copied.`
							: "Choose your workspace, coding agent and container setup."}
			</p>
			{error ? (
				<p role="alert" className="error">
					{error}
				</p>
			) : null}
			{saveError ? (
				<div role="alert" className="error">
					<p>{saveError}</p>
					<button type="button" onClick={() => writer.retry()}>
						Retry saving
					</button>
					<button type="button" onClick={() => writer.fork(newID())}>
						Save as new draft
					</button>
				</div>
			) : null}
			{!metadata && !error ? (
				<p role="status">Loading creation choices…</p>
			) : null}
			{review ? (
				<>
					{review.groups.map((group) => (
						<section className="form-section" key={group.label}>
							<h2>{group.label}</h2>
							<dl className="creation-summary">
								{group.rows.map((row) => (
									<div key={row.label}>
										<dt>{row.label}</dt>
										<dd>{row.value}</dd>
									</div>
								))}
							</dl>
						</section>
					))}
					<section className="form-section">
						<h2>Before you create</h2>
						{review.notes.map((note) => (
							<p key={note}>{note}</p>
						))}
					</section>
				</>
			) : submission ? null : (
				<>
					{sourceIssue ? (
						<div className="form-section" role="alert">
							<p>{sourceIssue}</p>
							<button
								type="button"
								disabled={busy || !!saveError}
								onClick={() => void recover(identity.id)}
							>
								Recheck Copy source
							</button>
						</div>
					) : null}
					{stale ? (
						<div className="form-section" role="status">
							<p>
								This draft needs the current workstation defaults before review.
								Its saved version stays available.
							</p>
							<button
								type="button"
								disabled={busy || !!saveError}
								onClick={() => void cloneDraft()}
							>
								Copy edits into current defaults
							</button>
						</div>
					) : null}
					{metadata?.drafts.length ? (
						<details className="form-section">
							<summary>Saved creation drafts</summary>
							{metadata.drafts.map((draft) => (
								<p key={draft.id}>
									<button
										type="button"
										disabled={busy}
										onClick={() => void recover(draft.id)}
									>
										Resume {draft.label}
									</button>
								</p>
							))}
						</details>
					) : null}
					<fieldset disabled={busy || !metadata}>
						{groups.map((group) => (
							<details
								className="form-section creation-group"
								key={group.id}
								data-category-id={group.id}
								open={expanded[group.id] ?? false}
								onToggle={(event) => {
									const open = event.currentTarget.open;
									setExpanded((current) =>
										current[group.id] === open
											? current
											: { ...current, [group.id]: open },
									);
								}}
							>
								<summary>
									<h2>{group.label}</h2>
									<span>{groupSummary(group.fields, values)}</span>
								</summary>
								<ControlFields
									showHeading={false}
									control={{
										id: group.label,
										category: "creation",
										label: group.label,
										description: group.description,
										fields: group.fields,
										prompt_previews: group.prompt_previews,
									}}
									edits={{ [group.label]: values }}
									onChange={(_section, key, value) => change(key, value)}
								/>
							</details>
						))}
					</fieldset>
				</>
			)}
			<footer ref={footer} className="draft-footer lifecycle-actions">
				<span>
					{submission
						? "Creation submission saved in this browser"
						: saving
							? "Saving draft…"
							: identity.revision
								? "Draft saved on this computer"
								: "Edits save as you type"}
				</span>
				{!review && !submission && identity.revision ? (
					<button
						type="button"
						disabled={busy}
						onClick={() => setDiscard(true)}
					>
						Discard draft…
					</button>
				) : null}
				<button
					type="button"
					disabled={busy}
					onClick={
						review && !submission
							? () => {
									setReview(null);
									setError("");
								}
							: onBack
					}
				>
					{review && !submission ? "Back to editing" : "Back"}
				</button>
				<button
					type="button"
					className="primary"
					disabled={
						busy ||
						(!submission &&
							(!metadata || !!saveError || stale || !!sourceIssue))
					}
					onClick={() => void (review || submission ? apply() : preview())}
				>
					{busy ? <LoaderCircle className="spin" size={18} /> : null}
					{submission
						? "Retry same submission"
						: review
							? "Create and start sandbox"
							: "Review sandbox"}
				</button>
			</footer>
			{discard ? (
				<DiscardDialog
					kind="creation"
					name={String(values.name || "Untitled sandbox")}
					busy={busy}
					error={error}
					onCancel={() => setDiscard(false)}
					onDiscard={() => void discardDraft()}
				/>
			) : null}
		</div>
	);
}
