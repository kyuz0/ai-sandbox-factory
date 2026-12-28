import { ArrowLeft, ArrowRight, ChevronDown, LoaderCircle } from "lucide-react";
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
import { CollectionTable } from "./CollectionTable";
import { type CleanupTarget, CreationCleanup } from "./CreationCleanup";
import {
	type CreationPrivateFields,
	creationCredentialPayload,
	displayedCreationCredentials,
	enterCreationCredential,
} from "./creationCredentials";
import { DraftQueue } from "./draftQueue";
import { ControlFields } from "./Fields";
import { equal, flatten, groupSummary } from "./forms";
import { GuidedAccess } from "./GuidedAccess";
import { GuidedModel } from "./GuidedModel";
import { GuidedSummary, SavedSetups } from "./GuidedSummary";
import {
	activeProviders,
	canGuide,
	type GuidedRow,
	modelIssue,
	type SavedSetup,
	type Simple,
	type Step,
	searchRevision,
	usesModel,
	withoutWebsiteSearch,
	workspaceChange,
} from "./guided";
import "./Guided.css";
import { KeepEditing, LeavePasswords } from "./LeavePasswords";
import { DiscardDialog } from "./SettingsView";
import { orderCreationGroups } from "./settingsCategories";
import type { Control, Draft, Field, Form, Job, Values } from "./types";
import { useActionError } from "./useActionError";
import { useFooterSpace } from "./useFooterSpace";

interface Profile {
	id: string;
	label: string;
	agents: string[];
}
interface Archive {
	label: string;
	sha256: string;
	requirements: {
		extra_folders?: { name: string; read_only: boolean }[];
		aws_access?: { profile: boolean };
		knowledge_embedding?: boolean;
	};
	notices: string[];
}
interface Metadata {
	simple?: Simple;
	archive?: Archive;
	copy_sign_in_agents?: string[];
	values: Values;
	profiles: Profile[];
	agents: [string, string][];
	drafts: { id: string; revision: number; label: string; source: string }[];
	prompt?: Control;
	controls?: Control[];
}
interface Review {
	simple?: GuidedRow[];
	id: string;
	name: string;
	groups: { label: string; rows: { label: string; value: string }[] }[];
	notes: string[];
}

function guidedDefaults(data: Metadata) {
	return data.simple
		? {
				...data,
				values: data.simple.values,
				controls: data.simple.controls,
				prompt: data.simple.prompt,
			}
		: data;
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
	const [cleanupTarget, setCleanupTarget] = useState<CleanupTarget | null>(
		null,
	);
	const cleanupTrigger = useRef<HTMLButtonElement>(null);
	const baseline = useRef<Metadata | null>(null);
	const [step, setStep] = useState<Step>("workspace");
	const [returning, setReturning] = useState<GuidedRow | null>(null);
	const [shortcut, setShortcut] = useState<SavedSetup | null>(null);
	const editedIdentity = useRef(new Set<string>());
	const [alternative, setAlternative] = useState("");
	const [existing, setExisting] = useState("");
	const [metadata, setMetadata] = useState<Metadata | null>(null);
	const [loadAttempt, setLoadAttempt] = useState(0);
	const [values, setValues] = useState<Values>({});
	const snapshot = useRef<Values>({});
	const initialValues = useRef<Values>({});
	const initialControls = useRef<Control[]>([]);
	const [sectionEdits, setSectionEdits] = useState<Record<string, Values>>({});
	const edits = useRef<Record<string, Values>>({});
	const [keys, setKeys] = useState<Record<string, string>>({});
	const privateKeys = useRef<Record<string, string>>({});
	const enteredSetup = useRef<CreationPrivateFields>({});
	const [setupFields, setSetupFields] = useState<CreationPrivateFields>({});
	const epoch = useRef(0);
	const [loadingChoices, setLoadingChoices] = useState(false);
	const [findingModels, setFindingModels] = useState(false);
	const [updatingKeys, setUpdatingKeys] = useState(false);
	const portTimer = useRef<number | undefined>(undefined);
	const [choiceIssue, setChoiceIssue] = useState("");
	const invalidPorts =
		updatingKeys &&
		[
			"Invalid local model port range",
			"Enter ports from 1 to 65535.",
			"Enter the lower port first in each range.",
		].includes(choiceIssue);
	const pendingSelection = useRef<Promise<void> | null>(null);
	const [selecting, setSelecting] = useState(false);
	const [leaving, setLeaving] = useState(false);
	const leave = useRef<{
		promise: Promise<void>;
		resolve: () => void;
		reject: (error: Error) => void;
	} | null>(null);
	const cold = useRef(false);
	const [identity, setIdentity] = useState({ id: newID(), revision: 0 });
	const [saving, setSaving] = useState(false);
	const [saveError, setSaveError] = useState("");
	const [error, setError, errorRef] = useActionError<HTMLParagraphElement>();
	const [working, setBusy] = useState(false);
	const busy = working || selecting;
	const [review, setReview] = useState<Review | null>(null);
	const [submission, setSubmission] = useState<CreationSubmission | null>(null);
	const [stale, setStale] = useState(false);
	const [sourceIssue, setSourceIssue] = useState("");
	const admissionPending = useRef(false);
	const [discard, setDiscard] = useState(false);
	const [configuring, setConfiguring] = useState(false);
	const title = useRef<HTMLHeadingElement>(null);
	function changeStep(configure: boolean) {
		setConfiguring(configure);
		title.current?.focus({ preventScroll: true });
		window.scrollTo(0, 0);
	}
	const [expanded, setExpanded] = useState<Record<string, boolean>>({
		models: true,
		"primary-sign-in": true,
	});
	const invocation = useRef(newID());
	const live = useRef(true);
	const simple = values.simple ? metadata?.simple : undefined;
	// New starts in Simple. A missing response doesn't imply Expert mode.
	const simpleLayout = metadata
		? !!simple
		: !source && !submission && values.simple !== false;
	const model = !metadata || usesModel(values.primary_agent);
	const agentName =
		metadata?.agents.find(([id]) => id === values.primary_agent)?.[1] || "";
	const footer = useFooterSpace(!simpleLayout || !!submission);
	function go(next: Step) {
		setError("");
		setExisting("");
		setAlternative("");
		setStep(next);
		setReview(null);
		changeStep(next !== "workspace");
	}
	const queue = useRef<DraftQueue | null>(null);
	if (!queue.current)
		queue.current = new DraftQueue(
			identity,
			(id, sections) =>
				api<Draft>("/api/creation/draft", {
					...id,
					values: sections[0].values,
					...(sections.length > 1 ? { sections: sections.slice(1) } : {}),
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
	function clearKeys() {
		enteredSetup.current = {};
		setSetupFields({});
		privateKeys.current = {};
		setKeys({});
	}
	async function confirmLeaveKeys() {
		if (
			!Object.keys(privateKeys.current).length &&
			!Object.keys(enteredSetup.current).length
		)
			return;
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
	guard.current = async () => {
		while (pendingSelection.current) await pendingSelection.current;
		await writer.flush();
		await confirmLeaveKeys();
	};
	async function forkDraft() {
		try {
			await confirmLeaveKeys();
			if (!live.current) return;
			const id = newID();
			writer.fork(id);
			await reloadControls(snapshot.current, id);
		} catch (reason) {
			if (live.current && !(reason instanceof KeepEditing))
				setError(String(reason));
		}
	}
	function forms(): Form[] {
		return [
			{ section: "creation", values: snapshot.current },
			...Object.entries(edits.current).map(([section, values]) => ({
				section,
				values,
			})),
		];
	}
	function restore(rows: Form[]) {
		edits.current = Object.fromEntries(
			rows.map((row) => [row.section, row.values]),
		);
		setSectionEdits(edits.current);
	}
	function activeKeys() {
		return ["pi", "hermes", "opencode"].includes(
			String(snapshot.current.primary_agent),
		)
			? privateKeys.current
			: {};
	}
	function privateBody() {
		const search = activeKeys();
		const setup = creationCredentialPayload(
			enteredSetup.current,
			flatten(metadata?.controls || []),
			edits.current,
		);
		return {
			...(Object.keys(search).length ? { search_private: search } : {}),
			...(Object.keys(setup).length ? { credentials: setup } : {}),
		};
	}
	function changeChoice(section: string, key: string, value: Values[string]) {
		const control = flatten(metadata?.controls || []).find(
			(row) => row.id === section,
		);
		if (!control) return;
		const fields = { ...edits.current[section] };
		if (
			key !== "api_key" &&
			control.fields.find((item) => item.key === key)?.secret
		) {
			enteredSetup.current = enterCreationCredential(
				enteredSetup.current,
				control,
				fields,
				key,
				String(value),
			);
			setSetupFields(enteredSetup.current);
			return;
		}
		if (key === "api_key") {
			const provider = section.slice("search-provider:".length);
			const next = { ...privateKeys.current };
			if (value) {
				next[provider] = String(value);
				fields.replace_key = true;
				fields.included = true;
			} else {
				delete next[provider];
				delete fields.replace_key;
			}
			privateKeys.current = next;
			setKeys(next);
		} else {
			const field = control.fields.find((item) => item.key === key);
			if (!field) return;
			if (
				equal(field.value, value) &&
				!(
					control.action === "add-search-provider" &&
					key === "included" &&
					value
				)
			)
				delete fields[key];
			else fields[key] = value;
		}
		delete fields.settings_revision;
		const next =
			simple &&
			section === "destinations" &&
			key === "website_groups" &&
			Array.isArray(value) &&
			!value.length
				? withoutWebsiteSearch(edits.current)
				: { ...edits.current };
		if (Object.keys(fields).length)
			next[section] = {
				...fields,
				...(control.settings_revision
					? { settings_revision: control.settings_revision }
					: {}),
			};
		else delete next[section];
		edits.current = next;
		setSectionEdits(next);
		writer.queue(forms());
	}
	async function reloadControls(
		next: Values,
		draftID: string,
		keysOnly = false,
	) {
		window.clearTimeout(portTimer.current);
		setUpdatingKeys(keysOnly);
		const token = ++epoch.current;
		setLoadingChoices(true);
		setChoiceIssue("");
		try {
			const response = await api<{ controls: Control[] }>(
				"/api/creation/choices",
				{
					values: next,
					...(!keysOnly && forms().length > 1
						? { sections: forms().slice(1) }
						: {}),
				},
			);
			if (
				live.current &&
				epoch.current === token &&
				writer.identity.id === draftID
			) {
				if (next.simple && !keysOnly) {
					const changed = searchRevision(response.controls, edits.current);
					if (changed !== edits.current) {
						edits.current = changed;
						setSectionEdits(changed);
						writer.queue(forms());
					}
				}
				setMetadata((data) => {
					if (!data) return data;
					// A port edit must not reset other provider forms or connector recipients.
					const controls = keysOnly
						? [
								...response.controls.filter((c) =>
									c.id.startsWith("local-key:"),
								),
								...(data.controls || []).filter(
									(c) => !c.id.startsWith("local-key:"),
								),
							]
						: response.controls;
					return { ...data, controls };
				});
			}
		} catch (reason) {
			if (
				live.current &&
				epoch.current === token &&
				writer.identity.id === draftID
			)
				setChoiceIssue(
					reason instanceof Error ? reason.message : String(reason),
				);
		} finally {
			if (
				live.current &&
				epoch.current === token &&
				writer.identity.id === draftID
			)
				setLoadingChoices(false);
		}
	}
	useEffect(() => {
		live.current = true;
		let active = true;
		const firstDraft = writer.identity.id;
		if (loadAttempt) setError("");
		try {
			const prior = readCreationSubmission();
			setSubmission(prior);
			admissionPending.current = !!prior;
			cold.current = !!prior;
		} catch (reason) {
			setError(String(reason));
		}
		void choices(source)
			.then((data) => {
				if (!active || writer.identity.id !== firstDraft) return;
				baseline.current = data;
				const selected = snapshot.current;
				if (!source && selected.simple !== false && !selected.archive_request)
					data = guidedDefaults(data);
				setMetadata(data);
				const initial = selected.archive_request
					? {
							...data.values,
							archive_path: selected.archive_path,
							archive_request: selected.archive_request,
						}
					: data.values;
				snapshot.current = initial;
				initialValues.current = initial;
				initialControls.current = data.controls || [];
				setValues(initial);
				if (initial.archive_request)
					writer.queue([{ section: "creation", values: initial }]);
			})
			.catch((reason) => {
				if (active && writer.identity.id === firstDraft)
					setError(String(reason));
			});
		function protect(event: BeforeUnloadEvent) {
			if (
				pendingSelection.current ||
				writer.pending ||
				writer.failure ||
				Object.keys(privateKeys.current).length ||
				Object.keys(enteredSetup.current).length ||
				admissionPending.current
			) {
				event.preventDefault();
				event.returnValue = "";
			}
		}
		window.addEventListener("beforeunload", protect);
		return () => {
			active = false;
			window.clearTimeout(portTimer.current);
			++epoch.current;
			live.current = false;
			window.removeEventListener("beforeunload", protect);
		};
	}, [source, writer, setError, loadAttempt]);
	function patch(fields: Values) {
		const previous = snapshot.current.local_model_ports;
		snapshot.current = { ...snapshot.current, ...fields };
		setValues(snapshot.current);
		writer.queue(forms());
		if (previous !== snapshot.current.local_model_ports)
			void reloadControls(snapshot.current, writer.identity.id, true);
	}

	function change(key: string, value: Values[string]) {
		if (key === "local_model_ports") {
			saveChoice(key, value);
			// Invalidate the previous request immediately, even during the debounce.
			window.clearTimeout(portTimer.current);
			const owner = ++epoch.current;
			// If an agent, profile or editor change still needs its controls,
			// the replacement request must finish that work too.
			const keysOnly = updatingKeys || !(loadingChoices || choiceIssue);
			setUpdatingKeys(keysOnly);
			setLoadingChoices(true);
			setChoiceIssue("");
			portTimer.current = window.setTimeout(
				() => {
					if (live.current && owner === epoch.current)
						void reloadControls(snapshot.current, writer.identity.id, keysOnly);
				},
				value ? 450 : 0,
			);
			return;
		}
		if (key !== "profile" && key !== "primary_agent" && key !== "editor") {
			saveChoice(key, value);
			return;
		}
		const draftID = writer.identity.id;
		const previous = pendingSelection.current;
		setSelecting(true);
		const selected = (async () => {
			if (previous) await previous;
			await writer.flush();
			if (!live.current || writer.identity.id !== draftID) return;
			if (key !== "editor") await confirmLeaveKeys();
			if (!live.current || writer.identity.id !== draftID) return;
			saveChoice(key, value);
			void reloadControls(snapshot.current, draftID);
		})().catch((reason) => {
			if (
				!(reason instanceof KeepEditing) &&
				live.current &&
				writer.identity.id === draftID
			)
				setError(String(reason));
		});
		pendingSelection.current = selected;
		void selected.then(() => {
			if (pendingSelection.current === selected) {
				pendingSelection.current = null;
				if (live.current) setSelecting(false);
			}
		});
	}
	function saveChoice(key: string, value: Values[string]) {
		let next: Values = { ...snapshot.current, [key]: value };
		if (key === "name" || key === "workspace") editedIdentity.current.add(key);
		if (simple) {
			setExisting("");
			setAlternative("");
			if (key === "primary_agent") {
				setReturning(null);
				setShortcut(null);
				next.primary_auth = "login";
			} else if (["name", "workspace"].includes(key))
				next = {
					...snapshot.current,
					...workspaceChange(
						snapshot.current,
						simple.workspace_root,
						key,
						value,
						editedIdentity.current,
					),
				};
		}
		if (key === "local_model_ports" && next.guided) {
			next.saved_ports = value;
			next.local_chat_port = "";
			next.local_chat_model = "";
		}
		snapshot.current = next;
		setValues(next);
		writer.queue(forms());
	}
	function pickArchive(path: string) {
		snapshot.current = {
			...snapshot.current,
			archive_path: path,
			archive_request: newID(),
		};
		setValues(snapshot.current);
		if (metadata) writer.queue(forms());
	}
	async function inspectArchive(separate = false) {
		const selected = String(snapshot.current.archive_path || "");
		const id = separate
			? newID()
			: String(snapshot.current.archive_request || "");
		if (!selected || !id) return;
		setBusy(true);
		setError("");
		const owner = ++epoch.current;
		try {
			await guard.current?.();
			if (!live.current || owner !== epoch.current) return;
			if (separate) {
				writer.fork(newID());
				snapshot.current = { ...snapshot.current, archive_request: id };
				setValues(snapshot.current);
				writer.queue(forms());
				await writer.flush();
				if (!live.current || owner !== epoch.current) return;
			}
			const result = await api<Metadata & { draft: Draft }>(
				"/api/creation/import",
				{ id, revision: 0, source: selected },
			);
			if (!live.current || owner !== epoch.current) return;
			writer.adopt({ id: result.draft.id, revision: result.draft.revision });
			const next = result.draft.sections[0].values;
			initialValues.current = result.values;
			initialControls.current = result.controls || [];
			snapshot.current = next;
			setMetadata(result);
			restore(result.draft.sections.slice(1));
			clearKeys();
			setValues(next);
			setUpdatingKeys(false);
			setLoadingChoices(false);
			setChoiceIssue("");
			setSourceIssue("");
			setStale(false);
			setExpanded({ models: true, "primary-sign-in": true });
		} catch (reason) {
			if (
				live.current &&
				owner === epoch.current &&
				!(reason instanceof KeepEditing)
			)
				setError(String(reason));
		} finally {
			if (live.current && owner === epoch.current) setBusy(false);
		}
	}
	async function recover(id: string) {
		setBusy(true);
		setError("");
		try {
			await guard.current?.();
			const saved = await api<Draft>(`/api/drafts/${id}`);
			if (!live.current) return;
			if (
				saved.name !== "@creation" ||
				!saved.sections.length ||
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
				fresh = savedValues.import_id
					? await api<Metadata>("/api/creation/choices", {
							values: savedValues,
						})
					: await choices(savedSource);
				if (
					savedSource &&
					(fresh.values.source_instance !== savedValues.source_instance ||
						fresh.values.source_revision !== savedValues.source_revision)
				)
					throw new Error(
						"The saved source sandbox or its applied settings changed.",
					);
			} catch (reason) {
				if ((!savedSource && !savedValues.import_id) || !metadata) throw reason;
				// Identity choices and the draft index are shared. The selected
				// profile and prompt descriptors belong to the exact source.
				fresh = {
					agents: metadata.agents,
					drafts: metadata.drafts,
					values: savedValues,
					profiles: [],
				};
				issue = savedValues.import_id
					? `Could not verify the saved settings ZIP. ${reason} Your public edits are kept.`
					: `Could not verify the saved Copy source ${savedSource}. ${reason} Your public edits are kept. Restore the original source to review this copy.`;
			}
			if (!live.current) return;
			++epoch.current;
			window.clearTimeout(portTimer.current);
			setUpdatingKeys(false);
			setLoadingChoices(false);
			baseline.current = fresh;
			if (savedValues.guided) fresh = guidedDefaults(fresh);
			setMetadata(fresh);
			setStep("workspace");
			setReturning(null);
			setShortcut(null);
			setExisting("");
			setAlternative("");
			setChoiceIssue("");
			setSourceIssue(issue);
			initialValues.current = fresh.values;
			initialControls.current = fresh.controls || [];
			setStale(
				!savedSource &&
					!savedValues.import_id &&
					savedValues.defaults_receipt !== fresh.values.defaults_receipt,
			);
			writer.adopt({ id: saved.id, revision: saved.revision });
			snapshot.current = savedValues;
			editedIdentity.current = new Set(
				["name", "workspace"].filter((k) => savedValues[k]),
			);
			restore(saved.sections.slice(1));
			clearKeys();
			setValues(snapshot.current);
			if (
				!issue &&
				savedValues.defaults_receipt === fresh.values.defaults_receipt &&
				(saved.sections.length > 1 ||
					["primary_agent", "profile", "editor", "local_model_ports"].some(
						(key) => savedValues[key] !== fresh.values[key],
					))
			)
				await reloadControls(savedValues, saved.id);
			if (saved.sections.some((row) => row.values.replace_key))
				setError(
					"Reenter the selected Web Search keys before reviewing this draft.",
				);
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
			await guard.current?.();
			const original = await choices("");
			if (!live.current) return;
			baseline.current = original;
			const fresh = snapshot.current.guided
				? guidedDefaults(original)
				: { ...original };
			const next = {
				...fresh.values,
				...snapshot.current,
				defaults_receipt: fresh.values.defaults_receipt,
			};
			const refreshed = await api<{ controls: Control[] }>(
				"/api/creation/choices",
				{
					values: next,
					...(forms().length > 1 ? { sections: forms().slice(1) } : {}),
				},
			);
			if (!live.current) return;
			initialControls.current = fresh.controls || [];
			fresh.controls = refreshed.controls;
			const choicesById = new Map(
				flatten(fresh.controls).map((c) => [c.id, c]),
			);
			restore(
				Object.entries(edits.current).map(([section, values]) => {
					const revision = choicesById.get(section)?.settings_revision;
					return {
						section,
						values: {
							...values,
							...(revision ? { settings_revision: revision } : {}),
						},
					};
				}),
			);
			clearKeys();
			writer.adopt({ id: newID(), revision: 0 });
			snapshot.current = next;
			initialValues.current = fresh.values;
			setValues(next);
			setMetadata(fresh);
			setStale(false);
			writer.queue(forms());
			await writer.flush();
		} catch (reason) {
			if (live.current) setError(String(reason));
		} finally {
			if (live.current) setBusy(false);
		}
	}
	async function reviewConflicts() {
		setBusy(true);
		setError("");
		const id = writer.identity.id;
		try {
			if (!writer.identity.revision) writer.queue(forms());
			await writer.flush();
			if (live.current && writer.identity.id === id)
				setCleanupTarget({
					kind: "conflicts",
					name: String(snapshot.current.name || ""),
					draft: id,
					revision: writer.identity.revision,
				});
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
			if (writer.identity.revision === 0) writer.queue(forms());
			await writer.flush();
			const next = await api<Review>("/api/creation/review", {
				draft: writer.identity.id,
				revision: writer.identity.revision,
				...privateBody(),
			});
			if (live.current) {
				setReview(next);
				changeStep(true);
				if (returning) {
					const label = `Change ${returning.label}`;
					requestAnimationFrame(() => {
						const buttons = title.current
							?.closest(".creation-detail")
							?.querySelectorAll<HTMLButtonElement>(".guided-summary button");
						Array.from(buttons || [])
							.find((b) => b.getAttribute("aria-label") === label)
							?.focus({ preventScroll: true });
					});
				}
				setReturning(null);
				invocation.current = newID();
			}
		} catch (reason) {
			if (live.current) {
				setError(String(reason));
				if (
					reason instanceof APIError &&
					!snapshot.current.source &&
					!snapshot.current.import_id
				) {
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
			if (sourceIssue || snapshot.current.import_id) {
				clearKeys();
				setDiscard(false);
				onBack();
				return;
			}
			++epoch.current;
			window.clearTimeout(portTimer.current);
			setUpdatingKeys(false);
			setLoadingChoices(false);
			clearKeys();
			restore([]);
			setChoiceIssue("");
			editedIdentity.current.clear();
			snapshot.current = initialValues.current;
			setValues(initialValues.current);
			go("workspace");
			setShortcut(null);
			setReturning(null);
			setStale(false);
			setMetadata((data) =>
				data
					? {
							...data,
							controls: initialControls.current,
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
			const job = await api<Job>("/api/creation/apply", {
				...exact.body,
				...(cold.current ? { lookup_only: true } : privateBody()),
			});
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
				clearKeys();
				onJob(job);
			}
		} catch (reason) {
			let detail = String(reason);
			if (reason instanceof APIError && reason.admission === "not-admitted") {
				try {
					clearCreationSubmission(exact);
					admissionPending.current = false;
					if (live.current) {
						cold.current = false;
						setSubmission(null);
					}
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
						...(!simple ? [text("name", "Sandbox name")] : []),
						select(
							"primary_agent",
							simple ? "Agent" : "Coding agent",
							metadata.agents.map(([id, label]) => [label, id]),
						),
						...(simple ? [text("name", "Sandbox name")] : []),
						text(
							"workspace",
							simple ? "Workspace on this computer" : "Workspace folder",
							simple
								? undefined
								: "Deleting the sandbox keeps the files in this folder.",
						),
						{
							key: "mkdir",
							label: simple
								? "Create this folder if missing"
								: "Create the workspace folder if it does not exist",
							type: "checkbox",
							value: values.mkdir ?? false,
						},
					],
				},
				...(values.primary_agent !== "pi" &&
				values.primary_agent !== "hermes" &&
				values.primary_agent !== "opencode"
					? [
							{
								id: "primary-sign-in",
								label: "Sign-in",
								fields: [
									select("primary_auth", "Sign-in", [
										["Sign in separately", "login"],
										...(metadata.copy_sign_in_agents?.includes(
											String(values.primary_agent),
										)
											? [
													["Copy sign-in from this computer", "copy"] as [
														string,
														string,
													],
												]
											: []),
									]),
								],
							},
						]
					: []),
				{
					id: "folders",
					label: "Folders",
					fields: [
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
						select("editor", "Open with", [
							[
								values.primary_agent === "hermes"
									? "Hermes Webapp"
									: values.primary_agent === "opencode"
										? "OpenCode Web"
										: "Browser editor",
								"browser",
							],
							[
								values.primary_agent === "hermes"
									? "Hermes CLI"
									: values.primary_agent === "opencode"
										? "OpenCode CLI"
										: "Terminal",
								"pi",
							],
						]),
						{
							key: "open_editor",
							label: "Offer to open the client when creation finishes",
							type: "checkbox",
							value: values.open_editor ?? false,
						},
						...(values.primary_agent === "hermes" ||
						values.primary_agent === "opencode"
							? []
							: [
									{
										key: "allow_uploads",
										label: "Allow file uploads",
										type: "checkbox",
										value: values.allow_uploads ?? false,
										visible_when: { editor: "browser" },
									} as Field,
								]),
					],
				},
				...(values.primary_agent === "hermes"
					? []
					: [
							{
								id:
									values.primary_agent === "pi"
										? "agent-tools"
										: "primary-browser",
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
						]),
				...(values.primary_agent === "pi" ||
				values.primary_agent === "hermes" ||
				values.primary_agent === "opencode"
					? [
							{
								id: "models",
								label: "Models",
								fields: [
									text(
										"local_model_ports",
										"Local model ports",
										values.primary_agent === "opencode"
											? "Enter your local server ports (for example 8000) or add a provider. OpenCode needs a model to start a chat."
											: "Enter the ports your server uses, for example 8000 or 8000,8081. Leave blank to skip local models.",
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
	const subcontrols =
		(loadingChoices || choiceIssue) && !updatingKeys
			? []
			: metadata?.controls || [];
	for (const control of subcontrols) {
		if (!sourceGroups.some((group) => group.id === control.category))
			sourceGroups.push({
				id: control.category,
				label: control.label,
				fields: [],
			});
	}
	const displayedEdits: Record<string, Values> = { ...sectionEdits };
	for (const control of flatten(subcontrols)) {
		const fields = displayedCreationCredentials(
			setupFields,
			control,
			sectionEdits[control.id] || {},
		);
		if (Object.keys(fields).length)
			displayedEdits[control.id] = { ...sectionEdits[control.id], ...fields };
	}
	for (const [provider, key] of Object.entries(keys)) {
		const id = `search-provider:${provider}`;
		displayedEdits[id] = { ...displayedEdits[id], api_key: key };
	}
	const groups = orderCreationGroups(
		sourceGroups,
		String(values.primary_agent || "pi"),
	);
	const visibleSubcontrols = subcontrols
		.filter(
			(control) =>
				control.id !== "destinations" || values.network === "allowlist",
		)
		.map((control) =>
			control.id === "features" && values.browser
				? {
						...control,
						fields: control.fields.map((field) =>
							field.depends === "browser" ? { ...field, depends: "" } : field,
						),
					}
				: control,
		);
	const categorySummary = (group: (typeof groups)[number]) => {
		if (group.id === "folders") {
			const extras = Array.isArray(values.extra_folders)
				? values.extra_folders.length
				: 0;
			return [
				values.working_directory && values.working_directory !== "."
					? String(values.working_directory)
					: "Workspace root",
				extras ? `${extras} additional` : "",
			]
				.filter(Boolean)
				.join(" · ");
		}
		if (group.id === "models" && updatingKeys && choiceIssue)
			return invalidPorts
				? "Check local model ports"
				: "Could not load API keys";
		if (group.id === "editor-settings") {
			const mode = group.fields.find((f) => f.key === "editor");
			const client = mode?.choices?.find(([, id]) => id === values.editor)?.[0];
			const connection = displayedEdits["editor-connection"];
			return (
				[
					client,
					values.editor === "browser" && connection?.set_password && "Password",
					values.editor === "browser" && connection?.tls && "HTTPS",
					values.primary_agent !== "hermes" &&
						values.primary_agent !== "opencode" &&
						values.editor === "browser" &&
						values.allow_uploads &&
						"Uploads",
					values.primary_agent === "hermes" &&
						displayedEdits["hermes-mobile"]?.hermes_mobile &&
						"Hermes Mobile",
					values.open_editor && "Offer to open",
				]
					.filter(Boolean)
					.join(" · ") || "Not configured"
			);
		}
		if (group.id === "communications") {
			const slack = visibleSubcontrols
				.find((c) => c.id === "communications")
				?.fields.find((f) => f.key === "slack");
			if (slack)
				return (displayedEdits.communications?.slack ?? slack.value)
					? "Slack on"
					: "Slack off";
		}
		if (group.id === "advisors") {
			const advisors = visibleSubcontrols.find((c) => c.id === "advisors");
			return (
				advisors?.fields
					.filter(
						(f) => !f.depends && (displayedEdits.advisors?.[f.key] ?? f.value),
					)
					.map((f) => f.label.split(" (")[0])
					.join(", ") || "None selected"
			);
		}
		const parts =
			group.id === "models"
				? values.local_model_ports
					? [`Local · ${values.local_model_ports}`]
					: []
				: group.fields.length
					? [groupSummary(group.fields, values)]
					: [];
		for (const control of visibleSubcontrols.filter(
			(item) => item.category === group.id,
		)) {
			if (control.action === "choose-creation-provider") {
				for (const child of control.children || []) {
					const enabled =
						displayedEdits[child.id]?.enabled ??
						child.fields.find((field) => field.key === "enabled")?.value;
					if (enabled) parts.push(child.label);
				}
			} else if (control.id === "image-generation") {
				if (
					displayedEdits[control.id]?.image_generation ??
					control.fields.find((f) => f.key === "image_generation")?.value
				)
					parts.push("Image generation on");
			} else if (control.id === "voice-output") {
				if (
					displayedEdits[control.id]?.voice_output ??
					control.fields.find((f) => f.key === "voice_output")?.value
				)
					parts.push("Voice output on");
			} else if (control.id === "voice-input") {
				if (
					displayedEdits[control.id]?.voice_input ??
					control.fields.find((f) => f.key === "voice_input")?.value
				)
					parts.push("Voice input on");
			} else if (
				control.fields.length &&
				!control.id.startsWith("local-key:")
			) {
				parts.push(
					groupSummary(control.fields, displayedEdits[control.id] || {}),
				);
			}
		}
		return (
			parts.filter((part) => part !== "Not configured").join(" · ") ||
			"Not configured"
		);
	};
	const untouched =
		!identity.revision &&
		!saving &&
		!saveError &&
		!Object.keys(setupFields).length &&
		!Object.keys(keys).length;
	const modeAvailable =
		(metadata
			? metadata.simple && !values.source && !values.import_id
			: !source && !values.archive_request) && !submission;
	function switchMode(toSimple: boolean) {
		if (!metadata) {
			// Remember an explicit choice without saving an incomplete draft.
			snapshot.current = { ...snapshot.current, simple: toSimple };
			setValues(snapshot.current);
			return;
		}
		const original = baseline.current;
		if (!original?.simple || !!simple === toSimple) return;
		setError("");
		if (untouched || !values.guided) {
			const target = toSimple ? guidedDefaults(original) : original;
			const next = { ...target.values };
			if (!untouched) {
				const identityKeys = ["name", "workspace", "mkdir", "primary_agent"];
				if (
					Object.keys(edits.current).length ||
					Object.keys(setupFields).length ||
					Object.keys(values).some(
						(key) =>
							!identityKeys.includes(key) &&
							!equal(values[key], initialValues.current[key]),
					)
				) {
					setError(
						"This draft uses custom workstation settings. Continue in Expert to keep those settings. Start a new sandbox for Simple defaults.",
					);
					return;
				}
				for (const key of identityKeys)
					if (key !== "mkdir" || values.workspace || values.mkdir)
						next[key] = values[key];
			}
			initialValues.current = target.values;
			initialControls.current = target.controls || [];
			setMetadata({
				...metadata,
				controls: target.controls,
				prompt: target.prompt,
			});
			snapshot.current = next;
			setValues(next);
			if (!untouched) {
				writer.queue(forms());
				void reloadControls(next, writer.identity.id);
			}
			go("workspace");
		} else {
			if (toSimple) {
				const issue = canGuide(
					values,
					original.simple,
					subcontrols,
					sectionEdits,
				);
				if (issue) {
					setError(issue);
					return;
				}
				const [provider] = activeProviders(subcontrols, sectionEdits);
				const source = provider
					? provider.id.startsWith("hosted:")
						? "hosted"
						: "plugin"
					: "local";
				patch({ simple: true, simple_source: source });
				go(configuring ? "model" : "workspace");
			} else {
				patch({ simple: false });
				go(configuring ? "model" : "workspace");
			}
		}
		setReturning(null);
		setShortcut(null);
	}
	function loadSaved(setup: SavedSetup) {
		if (!simple || !untouched) return;
		const preset = simple.presets.find((p) => p.id === setup.preset);
		if (!preset) return;
		const sections: Form[] = [
			{ section: "destinations", values: { website_groups: preset.groups } },
		];
		if (setup.agent === "pi")
			sections.push({
				section: "approval-settings",
				values: { approval: setup.approval },
			});
		if (!usesModel(setup.agent))
			sections.push({
				section: "primary-approvals",
				values: { native_approval: setup.approval },
			});
		restore(sections);
		setShortcut(setup);
		patch({ primary_agent: setup.agent, saved_ports: setup.ports });
		go("workspace");
		void reloadControls(snapshot.current, writer.identity.id);
	}
	const returnToReview = !!returning || (step === "model" && !!shortcut);
	async function advance(existingPath?: string) {
		if (step === "workspace") {
			if (!/^[a-z0-9][a-z0-9-]*$/.test(String(values.name || ""))) {
				setError(
					"Use lowercase letters, numbers and hyphens for the sandbox name. Start with a letter or number.",
				);
				return;
			}
			if (!values.workspace) {
				setError("Choose a workspace folder.");
				return;
			}
			if (existingPath) {
				editedIdentity.current.add("workspace");
				patch({ mkdir: false, workspace: existingPath });
			} else {
				setBusy(true);
				try {
					const folder = await api<{
						exists: boolean;
						path: string;
						suggestion?: string;
					}>("/api/creation/workspace", {
						workspace: values.workspace,
						name: values.name,
					});
					if (!live.current) return;
					if (folder.suggestion) {
						setAlternative(folder.suggestion);
						return;
					}
					if (folder.exists && values.mkdir) {
						setExisting(folder.path);
						requestAnimationFrame(() =>
							title.current
								?.closest(".creation-detail")
								?.querySelector<HTMLButtonElement>(".existing-workspace button")
								?.focus(),
						);
						return;
					}
					if (!folder.exists && !values.mkdir) {
						setError(
							"Choose an existing folder or enable creation of the missing folder.",
						);
						return;
					}
				} catch (reason) {
					if (live.current) setError(String(reason));
					return;
				} finally {
					if (live.current) setBusy(false);
				}
			}
		}
		if (step === "model") {
			const issue = modelIssue(values, subcontrols, displayedEdits);
			if (issue) {
				setError(issue);
				return;
			}
		}
		if (step === "access" || returnToReview) await preview();
		else go(step === "workspace" ? "model" : "access");
	}
	function editSummary(row: GuidedRow) {
		if (!row.step) return;
		if (row.step === "expert") {
			switchMode(false);
			return;
		}
		setReturning(row);
		if (row.step === "access") setShortcut(null);
		go(row.step);
		requestAnimationFrame(() => {
			if (row.label === "Scratch VM") {
				const vm = title.current
					?.closest(".creation-detail")
					?.querySelector<HTMLDetailsElement>(".guided-scratch");
				if (vm) {
					vm.open = true;
					vm.querySelector("summary")?.focus();
					vm.scrollIntoView({ block: "center" });
					return;
				}
			}
			const target =
				row.label === "Workspace"
					? '[data-field="workspace"] input'
					: row.label === "Agent"
						? '[data-field="primary_agent"] select'
						: row.label === "Approvals"
							? ".guided-panel select"
							: row.step === "access"
								? ".guided-options input, .guided-restore"
								: ".guided-panel select";
			title.current
				?.closest(".creation-detail")
				?.querySelector<HTMLElement>(target)
				?.focus();
		});
	}
	const steps = simpleLayout
		? ["Workspace", model ? "Model" : "Sign-in", "Access", "Review"]
		: ["Workspace", "Configure", "Review"];
	const current = review
		? steps.length - 1
		: !configuring
			? 0
			: simple && step === "access"
				? 2
				: 1;
	const signIn = sourceGroups.find((group) => group.id === "primary-sign-in");
	const blocked =
		busy ||
		findingModels ||
		!!saveError ||
		stale ||
		!!sourceIssue ||
		!!choiceIssue ||
		loadingChoices;
	const backToEdit = () => {
		setReview(null);
		changeStep(true);
		setError("");
	};
	function editGroup(id: string) {
		if (simple) switchMode(false);
		const workspace = id === "identity";
		setReview(null);
		setError("");
		if (!workspace) setExpanded((current) => ({ ...current, [id]: true }));
		changeStep(!workspace);
		requestAnimationFrame(() => {
			const target = title.current
				?.closest(".creation-detail")
				?.querySelector<HTMLElement>(
					workspace
						? '[data-field="name"] input'
						: `[data-category-id="${id}"] > summary`,
				);
			target?.focus({ preventScroll: true });
			target?.scrollIntoView({ block: "center" });
		});
	}
	const reviewGroups = review?.groups.map((group) => {
		const target = groups.find((entry) => entry.label === group.label);
		return (
			<section className="form-section" key={group.label}>
				<div className="review-heading">
					<h2>{group.label}</h2>
					{target && !submission && (
						<button
							type="button"
							className="text-button"
							aria-label={`Edit ${group.label}`}
							disabled={busy}
							onClick={() => editGroup(target.id)}
						>
							Edit
						</button>
					)}
				</div>
				<dl className="creation-summary">
					{group.rows.map((row) => (
						<div key={row.label}>
							<dt>{row.label}</dt>
							<dd>{row.value}</dd>
						</div>
					))}
				</dl>
			</section>
		);
	});
	return (
		<div
			className={`settings-page creation-detail${simpleLayout ? " guided" : ""}`}
		>
			<button
				type="button"
				className="breadcrumb"
				disabled={busy}
				onClick={onBack}
			>
				<ArrowLeft size={20} /> Sandboxes
			</button>

			<div className="creation-title">
				<h1 ref={title} tabIndex={-1}>
					{submission && !review
						? "Check creation submission"
						: review
							? simple
								? `Review ${review.name}`
								: "Review new sandbox"
							: values.source
								? "Copy sandbox settings"
								: "New sandbox"}
				</h1>
				{modeAvailable && !review && (
					<div className="setup-modes">
						<button
							type="button"
							aria-pressed={simpleLayout}
							disabled={busy || loadingChoices}
							onClick={() => switchMode(true)}
						>
							Simple
						</button>
						<button
							type="button"
							aria-pressed={!simpleLayout}
							disabled={busy || loadingChoices}
							onClick={() => switchMode(false)}
						>
							Expert
						</button>
					</div>
				)}
			</div>
			{(!simpleLayout || submission) && (
				<p className="subtitle">
					{submission && !review
						? `Factory may already be creating ${submission.name}. Retry the saved submission to open its job.`
						: review
							? "Check your settings before you start."
							: configuring
								? [
										values.name,
										metadata?.agents.find(
											([id]) => id === values.primary_agent,
										)?.[1],
										values.workspace,
									]
										.filter(Boolean)
										.join(" · ")
								: values.source
									? `Copying settings from ${values.source}. Choose a new name and workspace. The copy gets a fresh private home. Search keys require an explicit selection.`
									: metadata?.archive
										? `Imported settings from ${metadata.archive.label}. Choose a new name, workspace and local connections.`
										: "Choose a coding agent and the folder it will work in."}
				</p>
			)}
			{!submission && (
				<ol className="creation-steps" aria-label="Sandbox setup">
					{steps.map((label, i) => (
						<li key={label} aria-current={i === current ? "step" : undefined}>
							<span>{i + 1}. </span>
							{label}
						</li>
					))}
				</ol>
			)}
			{simple && review && !submission && (
				<div className="review-actions">
					<button
						type="button"
						disabled={busy}
						onClick={() => go(shortcut ? "model" : "access")}
					>
						Back
					</button>
					<button
						type="button"
						className="primary"
						disabled={busy}
						onClick={() => void apply()}
					>
						{busy && <LoaderCircle size={18} className="spin" />}Create and
						start sandbox
					</button>
				</div>
			)}
			{error ? (
				<p
					role="alert"
					className="error action-error"
					ref={errorRef}
					tabIndex={-1}
				>
					{error}
				</p>
			) : null}
			{saveError ? (
				<div role="alert" className="error">
					<p>{saveError}</p>
					<button type="button" onClick={() => writer.retry()}>
						Retry saving
					</button>
					<button type="button" onClick={() => void forkDraft()}>
						Save as new draft
					</button>
				</div>
			) : null}
			{choiceIssue && !updatingKeys ? (
				<div role="alert" className="error">
					{choiceIssue}{" "}
					<button
						type="button"
						onClick={() =>
							void reloadControls(snapshot.current, writer.identity.id)
						}
					>
						Reload choices
					</button>
				</div>
			) : null}
			{loadingChoices && !updatingKeys ? (
				<p role="status">Loading choices for this coding agent and profile…</p>
			) : null}
			{!metadata && !submission && error && !values.archive_request ? (
				<button
					type="button"
					onClick={() => setLoadAttempt((attempt) => attempt + 1)}
				>
					Retry loading choices
				</button>
			) : null}
			{!metadata && !error && !submission ? (
				<p role="status">Loading creation choices…</p>
			) : null}
			{review ? (
				<>
					{simple && review.simple ? (
						<>
							<GuidedSummary
								rows={review.simple}
								model={model && !!values.local_chat_model}
								change={submission ? undefined : editSummary}
								disabled={busy}
							/>
							<details className="form-section expand-group creation-disclosure">
								<summary>
									<ChevronDown size={18} />
									All settings
								</summary>
								<div className="accordion-body">{reviewGroups}</div>
							</details>
						</>
					) : (
						reviewGroups
					)}
					<section className="form-section">
						<h2>What happens next</h2>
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
								{values.import_id
									? "Recheck settings ZIP"
									: "Recheck Copy source"}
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
					<div hidden={configuring}>
						{simple && shortcut && (
							<p className="guided-choice">
								Using {shortcut.name} · Confirm your model and review access
								before creating.
							</p>
						)}
						{groups
							.filter((group) => group.id === "identity")
							.map((group) => (
								<fieldset
									key={group.id}
									disabled={busy}
									className="workspace-step"
									data-category-id={group.id}
								>
									<ControlFields
										showHeading={false}
										control={{
											id: group.label,
											category: "creation",
											label: group.label,
											fields: group.fields,
										}}
										edits={{ [group.label]: values }}
										onChange={(_section, key, value) => change(key, value)}
									/>

									{simple && (
										<>
											<p className="field-help">
												{agentName} can edit the files here. They stay on this
												computer when you delete the sandbox.
											</p>
											{alternative && (
												<div className="guided-warning" role="alert">
													<p>
														This sandbox name is taken. Choose a different name.
													</p>
													<button
														type="button"
														onClick={() => change("name", alternative)}
													>
														Use {alternative}
													</button>
												</div>
											)}
											{existing && (
												<div
													className="guided-warning existing-workspace"
													role="alert"
												>
													<strong>{existing} already exists.</strong>
													<p>
														Edits change the originals in this folder. Choose a
														different path or confirm this one.
													</p>
													<button
														type="button"
														onClick={() => void advance(existing)}
													>
														Use existing folder
													</button>
												</div>
											)}
											<div className="guided-links">
												<span>
													{
														metadata?.profiles.find(
															(p) => p.id === values.profile,
														)?.label
													}{" "}
													·{" "}
													{
														sourceGroups
															.find((group) => group.id === "editor-settings")
															?.fields[0].choices?.find(
																([, id]) => id === values.editor,
															)?.[0]
													}
												</span>
												<button
													type="button"
													className="text-button"
													disabled={loadingChoices}
													onClick={() => switchMode(false)}
												>
													Change in Expert
												</button>
											</div>
										</>
									)}
								</fieldset>
							))}

						{simple && metadata && untouched && !!simple.saved.length && (
							<SavedSetups
								simple={simple}
								agents={metadata.agents}
								select={loadSaved}
							/>
						)}
						{!source && !simpleLayout ? (
							<details className="form-section expand-group creation-disclosure">
								<summary>
									<ChevronDown size={18} />
									<span className="creation-archive-title">
										Import settings from a ZIP
									</span>
								</summary>
								<div className="accordion-body">
									<div className="field">
										<label htmlFor="creation-settings-archive">
											Settings ZIP on this computer
										</label>
										<input
											id="creation-settings-archive"
											value={String(values.archive_path || "")}
											disabled={busy}
											onChange={(event) => pickArchive(event.target.value)}
										/>
									</div>
									<div className="group-actions">
										<button
											type="button"
											disabled={busy || loadingChoices || !values.archive_path}
											onClick={() => void inspectArchive()}
										>
											Inspect settings ZIP
										</button>
										{error && values.archive_path ? (
											<button
												type="button"
												className="creation-source-action"
												disabled={busy || loadingChoices}
												onClick={() => void inspectArchive(true)}
											>
												Inspect source in a new draft
											</button>
										) : null}
									</div>
								</div>
							</details>
						) : null}
						{metadata?.archive ? (
							<details className="form-section expand-group creation-disclosure">
								<summary>
									<ChevronDown size={18} />
									<span className="creation-archive-title">
										Imported settings · {metadata.archive.label}
									</span>
								</summary>
								<div className="accordion-body">
									<p className="creation-archive-digest">
										Verified SHA-256 <code>{metadata.archive.sha256}</code>
									</p>
									{metadata.archive.requirements.extra_folders?.length ? (
										<p>
											Choose a local folder for each imported mount in Folders,
											or remove the mount.
										</p>
									) : null}
									{metadata.archive.requirements.aws_access ? (
										<p>
											Choose a local profile or turn off AWS access in
											Connectors.
										</p>
									) : null}
									{metadata.archive.requirements.knowledge_embedding ? (
										<p>
											Choose keyword search or an embedding server in Document
											search.
										</p>
									) : null}
									{metadata.archive.notices.map((notice) => (
										<p key={notice}>{notice}</p>
									))}
								</div>
							</details>
						) : null}
						{metadata?.drafts.length ? (
							<details className="form-section expand-group creation-disclosure">
								<summary>
									<ChevronDown size={18} />
									Saved creation drafts
								</summary>
								<div className="accordion-body">
									<CollectionTable
										label="Saved creation drafts"
										columnLabels={{
											name: "Sandbox",
											description: "Source",
											version: "Revision",
										}}
										rows={metadata.drafts.map((draft) => ({
											id: draft.id,
											name: draft.label,
											description: draft.source || "Workstation defaults",
											version: String(draft.revision),
											details: [
												["Source", draft.source || "Workstation defaults"],
												["Draft revision", String(draft.revision)],
											],
											actions: (
												<button
													type="button"
													disabled={busy}
													aria-label={`Resume ${draft.label}`}
													onClick={() => void recover(draft.id)}
												>
													Resume
												</button>
											),
										}))}
									/>
								</div>
							</details>
						) : null}
					</div>

					{simple ? (
						configuring && (
							<>
								<p className="guided-context">
									{agentName} · {String(values.workspace)}
									{step === "access" && model && values.local_chat_model
										? ` · ${values.local_chat_model}`
										: ""}
								</p>
								<fieldset
									className="guided-panel"
									disabled={busy || (!updatingKeys && loadingChoices)}
								>
									{step === "access" ? (
										<GuidedAccess
											agentName={agentName}
											simple={simple}
											values={values}
											controls={subcontrols}
											edits={displayedEdits}
											change={changeChoice}
											patch={patch}
										/>
									) : model ? (
										<GuidedModel
											busy={findingModels}
											setBusy={setFindingModels}
											values={values}
											controls={subcontrols}
											edits={displayedEdits}
											change={changeChoice}
											patch={patch}
										/>
									) : (
										signIn && (
											<>
												<ControlFields
													showHeading={false}
													control={{ ...signIn, category: "creation" }}
													edits={{ [signIn.id]: values }}
													onChange={(_, key, value) => change(key, value)}
												/>
												<p className="field-help">
													{values.primary_auth === "copy"
														? "The sandbox will receive a copy of this computer’s sign-in."
														: "Sign in to " +
															agentName +
															" separately after startup."}
												</p>
											</>
										)
									)}
									{updatingKeys && loadingChoices && (
										<p role="status">Loading API key choices…</p>
									)}
									{updatingKeys && choiceIssue && (
										<p role="alert" className="error">
											{choiceIssue}{" "}
											<button
												type="button"
												onClick={() =>
													void reloadControls(
														snapshot.current,
														writer.identity.id,
														true,
													)
												}
											>
												Try again
											</button>
										</p>
									)}
									{step === "model" && shortcut && (
										<div className="guided-links">
											<span>
												From {shortcut.name} ·{" "}
												{
													simple.presets.find((p) => p.id === shortcut.preset)
														?.label
												}{" "}
												· Search off
											</span>
											<button
												type="button"
												className="text-button"
												disabled={blocked}
												onClick={() => {
													const issue = modelIssue(
														values,
														subcontrols,
														displayedEdits,
													);
													if (issue) {
														setError(issue);
														return;
													}
													setShortcut(null);
													go("access");
												}}
											>
												Change access
											</button>
										</div>
									)}
								</fieldset>
							</>
						)
					) : (
						<div hidden={!configuring} className="configuration-step">
							<fieldset disabled={busy || !metadata}>
								{groups
									.filter((group) => group.id !== "identity")
									.map((group) => (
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
												<ChevronDown size={18} />
												<h2>{group.label}</h2>
												<span>{categorySummary(group)}</span>
											</summary>
											{group.id === "models" && (
												<p className="model-guide">
													Use a local server, a hosted provider or both. After
													setup, choose a model in{" "}
													<strong>More actions → Models</strong>.
												</p>
											)}
											{group.id === "models" ? (
												<section className="local-server-setup">
													<h3>Local model server</h3>
													<p>
														Start your model server on this computer. Factory
														looks for models when you create the sandbox.
													</p>
													<ControlFields
														showHeading={false}
														control={{
															id: group.label,
															category: "creation",
															label: group.label,
															fields: group.fields,
														}}
														edits={{ [group.label]: values }}
														onChange={(_section, key, value) =>
															change(key, value)
														}
													/>
													{updatingKeys && loadingChoices ? (
														<span role="status">Loading API key choices…</span>
													) : updatingKeys && choiceIssue ? (
														<div className="port-issue" role="alert">
															{invalidPorts
																? "Use ports from 1 to 65535, separated by commas. For a range, enter the lower port first."
																: choiceIssue}
															{!invalidPorts && (
																<button
																	type="button"
																	onClick={() =>
																		void reloadControls(
																			snapshot.current,
																			writer.identity.id,
																			true,
																		)
																	}
																>
																	Try again
																</button>
															)}
														</div>
													) : (
														visibleSubcontrols
															.filter((c) => c.id.startsWith("local-key:"))
															.map((c) => (
																<ControlFields
																	key={c.id}
																	control={c}
																	showHeading={false}
																	edits={displayedEdits}
																	onChange={changeChoice}
																/>
															))
													)}
												</section>
											) : (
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
													onChange={(_section, key, value) =>
														change(key, value)
													}
												/>
											)}
											{group.id === "connectors" ? (
												<button
													type="button"
													className="creation-refresh"
													disabled={busy || loadingChoices}
													onClick={() =>
														void reloadControls(
															snapshot.current,
															writer.identity.id,
														)
													}
												>
													Refresh token choices
												</button>
											) : null}
											<div
												className="creation-options"
												inert={
													!updatingKeys && (loadingChoices || !!choiceIssue)
												}
												aria-busy={!updatingKeys && loadingChoices}
											>
												{visibleSubcontrols
													.filter(
														(c) =>
															c.category === group.id &&
															!c.id.startsWith("local-key:"),
													)
													.map((c) => (
														<ControlFields
															key={c.id}
															showHeading={
																c.label !== group.label &&
																c.id !== "advisors" &&
																c.id !== "image-generation"
															}
															control={c}
															edits={displayedEdits}
															onChange={changeChoice}
														/>
													))}
											</div>
										</details>
									))}
							</fieldset>
						</div>
					)}
				</>
			)}
			{!review &&
			!submission &&
			!configuring &&
			(!simple || !!alternative) &&
			metadata ? (
				<div className="group-actions">
					<button
						type="button"
						disabled={
							busy ||
							!!saveError ||
							stale ||
							!!sourceIssue ||
							!!choiceIssue ||
							loadingChoices
						}
						onClick={() => void reviewConflicts()}
						ref={cleanupTrigger}
					>
						Review name conflicts…
					</button>
				</div>
			) : null}

			{!metadata && !submission ? null : simple && !submission ? (
				!review && (
					<footer className="guided-footer">
						<div className="guided-pair">
							<button
								type="button"
								disabled={busy}
								onClick={
									configuring
										? () => {
												setReturning(null);
												go(step === "access" ? "model" : "workspace");
											}
										: onBack
								}
							>
								{configuring ? "Back" : "Cancel"}
							</button>
							<button
								type="button"
								className="primary"
								disabled={blocked || !!existing}
								onClick={() => void advance()}
							>
								{busy ? <LoaderCircle className="spin" size={18} /> : null}
								{returnToReview
									? returning
										? "Return to review"
										: "Review"
									: step === "workspace"
										? model
											? "Choose model"
											: "Choose sign-in"
										: step === "model"
											? "Choose access"
											: "Review"}
								<ArrowRight size={18} />
							</button>
						</div>
						<div className="guided-links">
							<span>
								{saving
									? "Saving draft…"
									: identity.revision
										? "Draft saved on this computer"
										: "Edits save as you type"}
							</span>
							{!!identity.revision && (
								<button
									type="button"
									className="text-button"
									disabled={busy}
									onClick={() => setDiscard(true)}
								>
									Discard draft…
								</button>
							)}
						</div>
					</footer>
				)
			) : (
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
								? backToEdit
								: configuring && !submission
									? () => changeStep(false)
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
								(!metadata ||
									(configuring &&
										(!!saveError ||
											stale ||
											!!sourceIssue ||
											!!choiceIssue ||
											loadingChoices))))
						}
						onClick={() =>
							review || submission
								? void apply()
								: configuring
									? void preview()
									: changeStep(true)
						}
					>
						{busy ? <LoaderCircle className="spin" size={18} /> : null}
						{submission ? (
							"Retry same submission"
						) : review ? (
							"Create and start sandbox"
						) : configuring ? (
							"Review sandbox"
						) : (
							<>
								Continue to settings <ArrowRight size={18} />
							</>
						)}
					</button>
				</footer>
			)}
			{cleanupTarget ? (
				<CreationCleanup
					target={cleanupTarget}
					onClose={() => {
						setCleanupTarget(null);
						requestAnimationFrame(() =>
							cleanupTrigger.current?.focus({ preventScroll: true }),
						);
					}}
				/>
			) : null}
			{leaving ? (
				<LeavePasswords
					description="Your public creation draft is saved. Leaving clears the Web Search keys and other private setup values entered in this tab."
					onKeep={() => {
						leave.current?.reject(new KeepEditing());
						leave.current = null;
						setLeaving(false);
					}}
					onLeave={() => {
						clearKeys();
						leave.current?.resolve();
						leave.current = null;
						setLeaving(false);
					}}
				/>
			) : null}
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
