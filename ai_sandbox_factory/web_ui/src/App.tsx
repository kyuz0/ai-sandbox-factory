import {
	Activity,
	Bell,
	BookOpen,
	Boxes,
	Info,
	ListTodo,
	LoaderCircle,
	Monitor,
	Plus,
	RefreshCw,
	Search,
	Server,
	Settings2,
	X,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { ActionMenu } from "./ActionMenu";
import { ActivityView } from "./ActivityView";
import {
	ApplicationUpdate,
	Command,
	ReleaseNotes,
	useApplicationUpdate,
} from "./ApplicationUpdate";
import {
	APIError,
	api,
	type CreationSubmission,
	type LibrarySubmission,
	pair,
	readCreationSubmission,
	readLibrarySubmission,
	saveLibrarySubmission,
} from "./api";
import { ChatCopyView } from "./ChatCopyView";
import { CLIRecipeView } from "./CLIRecipeView";
import { ConnectionsView } from "./ConnectionsView";
import {
	CleanupRecovery,
	type CleanupTarget,
	CreationCleanup,
} from "./CreationCleanup";
import type { CreationSetupTarget } from "./CreationFollowups";
import { CreationView } from "./CreationView";
import { DefaultsView } from "./DefaultsView";
import { DiagnosticsView } from "./DiagnosticsView";
import { FactoryUpdates } from "./FactoryUpdates";
import { JobsView } from "./JobsView";
import { KeepEditing } from "./LeavePasswords";
import { LibraryView } from "./LibraryView";
import { type LifecycleAction, LifecycleView } from "./LifecycleView";
import { TerminalDialog } from "./MaintenanceActions";
import { ModelsView } from "./ModelsView";
import { PackageInstallView } from "./PackageInstallView";
import { RequestView } from "./RequestView";
import { SavedServiceDataView } from "./SavedServiceDataView";
import { ScratchInventory } from "./ScratchInventory";
import { ScratchView } from "./ScratchView";
import { ServiceSetupView, type ServiceTab } from "./ServiceSetupView";
import { SettingsView } from "./SettingsView";
import { TransfersView } from "./TransfersView";
import type { Inventory, Job, Sandbox, SettingsData } from "./types";
import { useSandboxOpen } from "./useSandboxOpen";

type Page =
	| "vms"
	| "activity"
	| "sandboxes"
	| "library"
	| "defaults"
	| "jobs"
	| "requests";
type View =
	| { kind: "factory-updates" }
	| { kind: "page"; page: Page; skillDiscovery?: string; updatesFor?: string }
	| { kind: "request"; name: string; id: string }
	| { kind: "settings"; data: SettingsData }
	| { kind: "service-setup"; data: SettingsData; tab: ServiceTab }
	| { kind: "creation"; source: string }
	| { kind: "activity"; name: string; instance: string; saved?: boolean }
	| { kind: "diagnostics"; name: string; initialArea?: "Maintenance" }
	| { kind: "transfers" | "chat-copy"; name: string; instance: string }
	| {
			fromVMs?: boolean;
			kind: "packages" | "cli-recipe" | "service-data" | "scratch";
			name: string;
			instance: string;
	  }
	| { kind: "models"; name: string; instance?: string }
	| {
			kind: "connections";
			name: string;
			mode: "hosted" | "keys";
			instance?: string;
	  }
	| {
			kind: "lifecycle";
			name: string;
			action: LifecycleAction;
			instance?: string;
	  };

const navigation = [
	{ id: "sandboxes", label: "Sandboxes", icon: Boxes },
	{ id: "vms", label: "Scratch VMs", icon: Server },
	{ id: "activity", label: "Activity", icon: Activity },
	{ id: "library", label: "Library", icon: BookOpen },
	{ id: "defaults", label: "Defaults", icon: Settings2 },
	{ id: "jobs", label: "Jobs", icon: ListTodo },
] as const;
const running = (row: Sandbox) => row.status === "running";

function containerNotice(updates: Inventory["factory_updates"]) {
	return updates && (updates.available > 0 || updates.unknown > 0)
		? updates
		: null;
}

export function App() {
	const reviewButton = useRef<HTMLButtonElement>(null);
	const sandboxSearch = useRef<HTMLInputElement>(null);
	const sandboxOpen = useSandboxOpen();
	const [dismissedOpening, setDismissedOpening] = useState<string | null>(null);
	useEffect(() => {
		if (!dismissedOpening || sandboxOpen.openings[dismissedOpening]) return;
		const trigger = Array.from(
			document.querySelectorAll<HTMLButtonElement>("[data-open-sandbox]"),
		).find((button) => button.dataset.openSandbox === dismissedOpening);
		(
			trigger ||
			document.querySelector<HTMLButtonElement>(
				'nav[aria-label="Main navigation"] button[aria-current="page"], .requests-button',
			)
		)?.focus();
		setDismissedOpening(null);
	}, [dismissedOpening, sandboxOpen.openings]);
	const [cleanupTarget, setCleanupTarget] = useState<CleanupTarget | null>(
		null,
	);
	const [inventory, setInventory] = useState<Inventory | null>(null);
	const [view, setView] = useState<View>({ kind: "page", page: "sandboxes" });
	const page: Page =
		view.kind === "page"
			? view.page
			: view.kind === "scratch" && view.fromVMs
				? "vms"
				: view.kind === "request"
					? "requests"
					: view.kind === "activity"
						? "activity"
						: "sandboxes";
	const activeRequest = view.kind === "request" ? view : null;
	const selected = view.kind === "settings" ? view.data : null;
	const creation = view.kind === "creation" ? view : null;
	const modelsName = view.kind === "models" ? view.name : null;
	const connectionsName = view.kind === "connections" ? view.name : null;
	const connectionsMode = view.kind === "connections" ? view.mode : "hosted";
	const lifecycle = view.kind === "lifecycle" ? view : null;
	const [query, setQuery] = useState("");
	const [filter, setFilter] = useState("all");
	const [sandboxPage, setSandboxPage] = useState(0);
	const [error, setError] = useState("");
	const [dismissedNotices, setDismissedNotices] = useState<
		Record<string, string>
	>({});
	const [noticeFocus, setNoticeFocus] = useState(false);
	useEffect(() => {
		if (!noticeFocus) return;
		document
			.querySelector<HTMLButtonElement>(
				'nav[aria-label="Main navigation"] button[aria-current="page"], .requests-button',
			)
			?.focus();
		setNoticeFocus(false);
	}, [noticeFocus]);
	function noticeClose(key: string, identity: string, label: string) {
		return (
			<button
				type="button"
				className="dismiss-notice"
				aria-label={label}
				onClick={() => {
					setDismissedNotices((current) => ({ ...current, [key]: identity }));
					setNoticeFocus(true);
				}}
			>
				<X size={18} aria-hidden="true" />
			</button>
		);
	}
	const [loading, setLoading] = useState(true);
	const [pairingError, setPairingError] = useState("");
	const [note, setNote] = useState("");
	const guard = useRef<(() => Promise<void>) | null>(null);
	const request = useRef(0);
	const selectionRequest = useRef(0);
	const failedSelection = useRef<(() => Promise<View>) | null>(null);
	const [librarySubmission, setLibrarySubmission] =
		useState<LibrarySubmission | null>(null);
	const pendingLibrary = useRef<LibrarySubmission | null>(null);
	const [retryingLibrary, setRetryingLibrary] = useState(false);
	const [libraryRecoveryError, setLibraryRecoveryError] = useState("");
	const [creationSubmission, setCreationSubmission] =
		useState<CreationSubmission | null>(null);
	const [creationRecoveryError, setCreationRecoveryError] = useState("");
	function rememberLibrary(value: LibrarySubmission | null) {
		saveLibrarySubmission(value);
		pendingLibrary.current = value;
		setLibrarySubmission(value);
	}
	async function submitLibrary(
		body: LibrarySubmission["body"],
		title: string,
	): Promise<Job> {
		if (libraryRecoveryError)
			throw new APIError(libraryRecoveryError, 0, "not-admitted");
		if (
			pendingLibrary.current &&
			(pendingLibrary.current.body.invocation !== body.invocation ||
				pendingLibrary.current.body.review !== body.review ||
				pendingLibrary.current.body.confirmation !== body.confirmation)
		)
			throw new APIError(
				"A previous Library submission is not confirmed. Check Jobs or retry that exact submission before applying another change. Your drafts are kept.",
				0,
				"not-admitted",
			);
		try {
			rememberLibrary({ body: { ...body }, title });
		} catch (reason) {
			throw new APIError(
				`The submission was not sent because its retry record could not be saved: ${String(reason)}. Your draft is kept.`,
				0,
				"not-admitted",
			);
		}
		try {
			const job = await api<Job>("/api/library/apply", body);
			if (
				job?.kind !== "library" ||
				job.id !== body.review ||
				job.invocation !== body.invocation
			)
				throw new Error(
					"Factory's reply did not confirm this exact Library submission. Check Jobs or retry the saved submission; it will not start a second operation.",
				);
			if (pendingLibrary.current?.body.invocation === body.invocation)
				rememberLibrary(null);
			return job;
		} catch (reason) {
			if (
				reason instanceof APIError &&
				reason.admission === "not-admitted" &&
				pendingLibrary.current?.body.invocation === body.invocation
			)
				rememberLibrary(null);
			throw reason;
		}
	}
	async function retryLibrary() {
		const pending = pendingLibrary.current;
		if (!pending || retryingLibrary) return;
		setRetryingLibrary(true);
		try {
			await submitLibrary(pending.body, pending.title);
			setNote(
				"Library submission confirmed. Open Jobs to see its result. Your current form is kept.",
			);
		} catch (reason) {
			setNote(String(reason));
		} finally {
			setRetryingLibrary(false);
		}
	}

	const disconnected = "Can’t reach the web manager.";
	const refresh = useCallback(async (manual = false, polling = false) => {
		if (manual)
			setDismissedNotices((current) => ({ ...current, inventory: "" }));
		const identity = ++request.current;
		setLoading(true);
		try {
			const value = await api<Inventory>(
				polling ? "/api/inventory?poll=1" : "/api/inventory",
			).catch((reason) => {
				if (reason instanceof TypeError) throw new Error(disconnected);
				throw reason;
			});
			if (identity === request.current) {
				if (
					reviewButton.current === document.activeElement &&
					!containerNotice(value.factory_updates)
				) {
					sandboxSearch.current?.focus();
				}
				setInventory(value);
				setError("");
				setDismissedNotices((current) => ({
					...current,
					inventory: "",
					setup: value.setup_issues?.length ? current.setup : "",
				}));
				try {
					setCreationSubmission(readCreationSubmission());
					setCreationRecoveryError("");
				} catch (reason) {
					setCreationRecoveryError(String(reason));
				}
			}
		} catch (reason) {
			if (identity === request.current)
				setError(reason instanceof Error ? reason.message : String(reason));
		} finally {
			if (identity === request.current) setLoading(false);
		}
	}, []);

	useEffect(() => {
		let active = true;
		pair()
			.then(() => {
				if (active) {
					try {
						const pending = readLibrarySubmission();
						pendingLibrary.current = pending;
						setLibrarySubmission(pending);
					} catch (reason) {
						setLibraryRecoveryError(String(reason));
					}
					return refresh();
				}
			})
			.catch((reason) => {
				if (active) {
					setPairingError(
						reason instanceof Error ? reason.message : String(reason),
					);
					setLoading(false);
				}
			});
		return () => {
			active = false;
			request.current += 1;
			selectionRequest.current += 1;
		};
	}, [refresh]);

	const connected = inventory !== null;
	const update = useApplicationUpdate(connected);
	const dashboard = view.kind === "page" && view.page === "sandboxes";
	const showUpdate =
		dashboard &&
		error !== disconnected &&
		update?.available &&
		dismissedNotices.factory !== update.available;
	useEffect(() => {
		if (!connected || loading) return;
		const timer = setInterval(() => void refresh(false, true), 5000);
		return () => clearInterval(timer);
	}, [connected, loading, refresh]);

	async function transition(next: View | (() => Promise<View>)) {
		const owner = ++selectionRequest.current;
		let phase = typeof next === "function" ? "load" : "guard";
		failedSelection.current = null;
		setNote("");
		try {
			const target = typeof next === "function" ? await next() : next;
			if (owner !== selectionRequest.current) return;
			phase = "guard";
			if (guard.current) await guard.current();
			if (owner !== selectionRequest.current) return;
			guard.current = null;
			setView(target);
			setNote("");
		} catch (reason) {
			if (owner !== selectionRequest.current) return;
			if (reason instanceof KeepEditing) return;
			const message = reason instanceof Error ? reason.message : String(reason);
			if (phase === "load" && typeof next === "function") {
				failedSelection.current = next;
				setNote(`Could not open that view. ${message}`);
			} else {
				setNote(
					`Navigation paused to keep your edits. Use Retry saving or Save as new draft in the current form. ${message}`,
				);
			}
		}
	}

	function navigate(page: Page) {
		return transition({ kind: "page", page });
	}
	function openCreation(source = "") {
		return transition({ kind: "creation", source });
	}
	function openModels(name: string, instance?: string) {
		return transition({ kind: "models", name, instance });
	}
	function openConnections(
		name: string,
		mode: "hosted" | "keys" = "hosted",
		instance?: string,
	) {
		return transition({ kind: "connections", name, mode, instance });
	}
	function openSettings(row: Sandbox) {
		return transition(async () => ({
			kind: "settings",
			data: await api<SettingsData>(
				`/api/sandboxes/${encodeURIComponent(row.name)}/settings`,
			),
		}));
	}
	function openLifecycle(value: {
		name: string;
		action: LifecycleAction;
		instance?: string;
	}) {
		return transition({ kind: "lifecycle", ...value });
	}
	function openRequest(value: { name: string; id: string }) {
		return transition({ kind: "request", ...value });
	}
	function showJob() {
		selectionRequest.current += 1;
		guard.current = null;
		failedSelection.current = null;
		setNote("");
		setView({ kind: "page", page: "jobs" });
		void refresh();
	}
	function openCreationSetup(target: CreationSetupTarget) {
		if (target.kind === "open") {
			sandboxOpen.open(
				target.name,
				false,
				undefined,
				target.instance,
				target.editorTab,
			);
		} else if (target.kind === "models") {
			void openModels(target.name, target.instance);
		} else {
			void transition(async () => {
				const data = await api<SettingsData>(
					`/api/sandboxes/${encodeURIComponent(target.name)}/settings`,
				);
				if (data.instance !== target.instance)
					throw new Error(
						"This sandbox was replaced. Open its current Settings from Sandboxes; the previous setup is kept.",
					);
				return { kind: "service-setup", data, tab: "ssh" };
			});
		}
	}

	const requests =
		inventory?.sandboxes.filter((row) => row.request.attention) || [];
	const setupPlatform = inventory?.setup_platform ?? "linux";
	const setupName = { macos: "Mac", windows: "Windows", linux: "Linux" }[
		setupPlatform
	];
	const updates = containerNotice(inventory?.factory_updates);
	const rows = (inventory?.sandboxes || []).filter(
		(row) =>
			`${row.name} ${row.workspace} ${row.profile}`
				.toLocaleLowerCase()
				.includes(query.toLocaleLowerCase()) &&
			(filter === "all" ||
				(filter === "running" ? running(row) : !running(row))),
	);
	const perPage = 25;
	const pages = Math.max(1, Math.ceil(rows.length / perPage));
	const currentPage = Math.min(sandboxPage, pages - 1);
	const start = currentPage * perPage;
	useEffect(() => {
		setSandboxPage((previous) => Math.min(previous, pages - 1));
	}, [pages]);
	if (pairingError)
		return (
			<main className="pairing-error">
				<h1>Connect to AI Sandbox Factory</h1>
				<p role="alert">{pairingError}</p>
				<p>Run this in your terminal and open the new link once.</p>
				<code>ai-sandbox-factory web --no-browser</code>
			</main>
		);
	const requestList = inventory && (
		<section className="requests-list">
			{requests.length ? <h2>Needs your review</h2> : null}
			{requests.length ? (
				requests.map((row) => (
					<div className="request-row" key={row.name}>
						<Bell size={25} />
						<strong>{row.name}</strong>
						<span>
							{row.request.summary?.join("; ") ||
								row.request.status_label ||
								"Settings request"}
						</span>
						<button
							type="button"
							className="text-button"
							onClick={() => {
								if (row.request.id) {
									void openRequest({ name: row.name, id: row.request.id });
								}
							}}
						>
							Review request
						</button>
					</div>
				))
			) : (
				<p className="quiet">No settings requests need your attention.</p>
			)}
		</section>
	);

	return (
		<div className="app-shell">
			<aside className="global-rail">
				<div className="wordmark">
					AI SANDBOX<span>FACTORY</span>
				</div>
				<nav aria-label="Main navigation">
					{navigation.map((item) => (
						<button
							type="button"
							key={item.id}
							aria-label={item.label}
							title={item.label}
							className={page === item.id ? "selected" : ""}
							aria-current={page === item.id ? "page" : undefined}
							onClick={() => navigate(item.id)}
						>
							<item.icon size={25} />
							<span>{item.label}</span>
						</button>
					))}
				</nav>
				<div className="connection">
					<Monitor size={22} />
					<span className="connection-dot" />
					<span>Local computer</span>
				</div>
			</aside>
			<main className="main-content">
				<div className="top-actions">
					<button
						type="button"
						className="requests-button"
						onClick={() => navigate("requests")}
					>
						<Bell size={24} />
						Requests
						{requests.length ? (
							<span className="request-count">{requests.length}</span>
						) : null}
					</button>
					{view.kind === "page" && view.page === "sandboxes" ? (
						<button
							type="button"
							className="primary"
							disabled={!inventory}
							onClick={() => void openCreation()}
						>
							<Plus size={23} />
							New sandbox
						</button>
					) : null}
				</div>
				{showUpdate && update.available ? (
					<ApplicationUpdate
						key={update.available}
						update={update}
						close={noticeClose(
							"factory",
							update.available,
							"Dismiss Factory update",
						)}
					/>
				) : null}
				{inventory?.setup_issues?.length &&
				dismissedNotices.setup !== JSON.stringify(inventory.setup_issues) ? (
					<section
						className="opening-status host-setup-notice"
						aria-label={`${setupName} setup`}
					>
						{noticeClose(
							"setup",
							JSON.stringify(inventory.setup_issues),
							`Dismiss ${setupName} setup guidance`,
						)}
						<strong>Finish {setupName} setup</strong>
						{inventory.setup_issues.map((issue) => {
							const [message, ...diagnostic] = issue.split("\n");
							return (
								<div className="setup-issue" key={issue}>
									<p>{message}</p>
									{diagnostic.length ? (
										<details>
											<summary>Technical details</summary>
											<pre>{diagnostic.join("\n")}</pre>
										</details>
									) : null}
								</div>
							);
						})}
						<div className="buttons">
							<a
								href={`https://github.com/kyuz0/ai-sandbox-factory/blob/main/docs/platforms.md#${setupPlatform}`}
								target="_blank"
								rel="noreferrer"
							>
								{setupName} setup guide
							</a>
							<button type="button" onClick={() => void refresh(true)}>
								Check again
							</button>
						</div>
					</section>
				) : null}
				{inventory ? (
					<CleanupRecovery root={inventory.root} onOpen={setCleanupTarget} />
				) : null}
				{cleanupTarget ? (
					<CreationCleanup
						target={cleanupTarget}
						onClose={() => setCleanupTarget(null)}
						onResult={() => void refresh()}
					/>
				) : null}
				{error && dismissedNotices.inventory !== error ? (
					<div className="error dismissible-notice" role="alert">
						{noticeClose("inventory", error, "Dismiss inventory error")}
						<Info size={22} />
						{error === disconnected ? (
							<div>
								{error} Reopen it in a terminal.
								<Command command="ai-sandbox-factory web" />
							</div>
						) : (
							<span>{error}</span>
						)}
						<button type="button" onClick={() => void refresh(true)}>
							Retry
						</button>
					</div>
				) : null}
				{Object.entries(sandboxOpen.openings)
					.filter(
						([, opening]) => opening.error && lifecycle?.action !== "delete",
					)
					.map(([name, opening]) => (
						<section
							className="opening-status"
							key={name}
							aria-label={`Open ${name}`}
						>
							{opening.busy ? (
								<LoaderCircle size={17} className="spin" />
							) : null}
							<strong>{name}</strong>
							<span>{opening.message}</span>
							<button
								type="button"
								className="dismiss-opening"
								aria-label={`Dismiss Open notice for ${name}`}
								onClick={() => {
									sandboxOpen.dismiss(name);
									setDismissedOpening(name);
								}}
							>
								<X size={18} aria-hidden="true" />
							</button>
							{opening.error ? (
								<>
									<p className="error" role="alert">
										{opening.diagnosticInJobs
											? "See Jobs for details."
											: opening.error}
									</p>
									<div className="opening-actions">
										<button type="button" onClick={() => void navigate("jobs")}>
											Check Jobs
										</button>
										<button
											type="button"
											className="primary"
											onClick={() =>
												sandboxOpen.open(
													name,
													!!opening.freshAllowed,
													opening.target,
													opening.instance,
												)
											}
										>
											Try again
										</button>
									</div>
								</>
							) : null}
						</section>
					))}
				{view.kind === "page" &&
				view.page === "sandboxes" &&
				creationSubmission &&
				dismissedNotices.creation !== JSON.stringify(creationSubmission) ? (
					<section
						className="notice navigation-notice dismissible-notice"
						aria-label="Unconfirmed creation submission"
					>
						{noticeClose(
							"creation",
							JSON.stringify(creationSubmission),
							"Dismiss creation notice",
						)}
						<span>
							Creation of <strong>{creationSubmission.name}</strong> is not yet
							confirmed. Your saved draft is kept.
						</span>
						<div className="notice-actions">
							<button type="button" onClick={() => void openCreation()}>
								Check creation submission
							</button>
							<button type="button" onClick={() => void navigate("jobs")}>
								Check Jobs
							</button>
						</div>
					</section>
				) : null}
				{creationRecoveryError &&
				dismissedNotices.creationRecovery !== creationRecoveryError ? (
					<p className="error dismissible-notice" role="alert">
						{noticeClose(
							"creationRecovery",
							creationRecoveryError,
							"Dismiss creation recovery notice",
						)}
						{creationRecoveryError}
					</p>
				) : null}
				{librarySubmission &&
				dismissedNotices.library !== JSON.stringify(librarySubmission) ? (
					<section
						className="notice dismissible-notice"
						aria-label="Unconfirmed Library submission"
					>
						{noticeClose(
							"library",
							JSON.stringify(librarySubmission),
							"Dismiss Library notice",
						)}
						<p>
							<strong>Library submission not yet confirmed</strong>
						</p>
						<p>
							{librarySubmission.title}. Check Jobs for its result, or retry the
							exact submission. Your saved drafts are kept.
						</p>
						<div className="button-row">
							<button
								type="button"
								disabled={retryingLibrary}
								onClick={() => void retryLibrary()}
							>
								{retryingLibrary
									? "Checking submission…"
									: "Retry exact submission"}
							</button>
							<button type="button" onClick={() => void navigate("jobs")}>
								Check Jobs
							</button>
						</div>
					</section>
				) : null}
				{libraryRecoveryError &&
				dismissedNotices.libraryRecovery !== libraryRecoveryError ? (
					<p className="error dismissible-notice" role="alert">
						{noticeClose(
							"libraryRecovery",
							libraryRecoveryError,
							"Dismiss Library recovery notice",
						)}
						{libraryRecoveryError}
					</p>
				) : null}
				{note ? (
					<div className="notice navigation-notice" role="status">
						<span>{note}</span>
						<div className="notice-actions">
							{failedSelection.current ? (
								<button
									type="button"
									onClick={() => {
										const retry = failedSelection.current;
										if (retry) void transition(retry);
									}}
								>
									Retry opening
								</button>
							) : null}
							<button
								type="button"
								className="text-button"
								onClick={() => {
									failedSelection.current = null;
									setNote("");
								}}
							>
								Dismiss
							</button>
						</div>
					</div>
				) : null}
				{view.kind === "page" && view.page === "defaults" ? (
					<DefaultsView
						guard={guard}
						onBack={() => void navigate("sandboxes")}
						onJob={showJob}
					/>
				) : view.kind === "service-setup" ? (
					<ServiceSetupView
						key={`${view.data.name}:${view.data.instance}`}
						name={view.data.name}
						instance={view.data.instance}
						initialTab={view.tab}
						guard={guard}
						onBack={() =>
							void transition(async () => {
								const data = await api<SettingsData>(
									`/api/sandboxes/${encodeURIComponent(view.data.name)}/settings`,
								);
								if (data.instance !== view.data.instance)
									throw new Error(
										"This sandbox was replaced. Open its current Settings from Sandboxes; the previous draft is kept.",
									);
								return { kind: "settings", data };
							})
						}
						onJob={() => void navigate("jobs")}
					/>
				) : view.kind === "scratch" ? (
					<ScratchView
						key={`${view.name}:${view.instance}`}
						name={view.name}
						instance={view.instance}
						onJob={showJob}
						onBack={() => void navigate(view.fromVMs ? "vms" : "sandboxes")}
					/>
				) : view.kind === "service-data" ? (
					<SavedServiceDataView
						key={`${view.name}:${view.instance}`}
						name={view.name}
						instance={view.instance}
						guard={guard}
						onJob={showJob}
						onBack={() => void navigate("sandboxes")}
					/>
				) : view.kind === "packages" ? (
					<PackageInstallView
						key={`${view.name}:${view.instance}`}
						name={view.name}
						instance={view.instance}
						guard={guard}
						onJob={showJob}
						onBack={() => void navigate("sandboxes")}
					/>
				) : view.kind === "cli-recipe" ? (
					<CLIRecipeView
						key={`${view.name}:${view.instance}`}
						name={view.name}
						instance={view.instance}
						onBack={() => void navigate("sandboxes")}
					/>
				) : view.kind === "chat-copy" ? (
					<ChatCopyView
						key={`${view.name}:${view.instance}`}
						name={view.name}
						instance={view.instance}
						guard={guard}
						onBack={() => void navigate("sandboxes")}
						onJob={showJob}
					/>
				) : view.kind === "transfers" ? (
					<TransfersView
						key={`${view.name}:${view.instance}`}
						name={view.name}
						instance={view.instance}
						guard={guard}
						onBack={() => void navigate("sandboxes")}
						onJob={showJob}
					/>
				) : page === "activity" ? (
					<ActivityView
						startSaved={view.kind === "activity" && view.saved}
						key={view.kind === "activity" ? view.instance : "all"}
						name={view.kind === "activity" ? view.name : ""}
						instance={view.kind === "activity" ? view.instance : ""}
						onRequest={(name, id) => void openRequest({ name, id })}
						onBack={() => void navigate("sandboxes")}
					/>
				) : view.kind === "factory-updates" && inventory ? (
					<FactoryUpdates
						root={inventory.root}
						back={() => void navigate("sandboxes")}
						jobs={showJob}
						maintenance={(name, initialArea) =>
							void transition({ kind: "diagnostics", name, initialArea })
						}
					/>
				) : view.kind === "diagnostics" ? (
					<DiagnosticsView
						initialArea={view.initialArea}
						key={view.name}
						name={view.name}
						onOpenBrowser={(instance) =>
							sandboxOpen.open(view.name, false, {
								action: "open-browser",
								instance,
							})
						}
						opening={sandboxOpen.openings[view.name]}
						onBack={() => void navigate("sandboxes")}
						onRequest={(id) => void openRequest({ name: view.name, id })}
						onLifecycle={(action, instance) =>
							void openLifecycle({ name: view.name, action, instance })
						}
					/>
				) : connectionsName ? (
					<ConnectionsView
						key={`${connectionsMode}:${connectionsName}:${view.kind === "connections" ? view.instance || "" : ""}`}
						name={connectionsName}
						expectedInstance={
							view.kind === "connections" ? view.instance : undefined
						}
						mode={connectionsMode}
						onOther={() =>
							void openConnections(
								connectionsName,
								connectionsMode === "keys" ? "hosted" : "keys",
								view.kind === "connections" ? view.instance : undefined,
							)
						}
						guard={guard}
						onBack={() => void navigate("sandboxes")}
						onJob={showJob}
					/>
				) : modelsName ? (
					<ModelsView
						key={`${modelsName}:${view.kind === "models" ? view.instance || "" : ""}`}
						name={modelsName}
						expectedInstance={
							view.kind === "models" ? view.instance : undefined
						}
						guard={guard}
						onConnections={() =>
							void openConnections(
								modelsName,
								"hosted",
								view.kind === "models" ? view.instance : undefined,
							)
						}
						onBack={() => void navigate("sandboxes")}
						onJob={showJob}
					/>
				) : creation ? (
					<CreationView
						key={creation.source}
						source={creation.source}
						guard={guard}
						onBack={() => void navigate("sandboxes")}
						onJob={showJob}
					/>
				) : lifecycle ? (
					<LifecycleView
						key={`${lifecycle.name}-${lifecycle.action}`}
						name={lifecycle.name}
						action={lifecycle.action}
						instance={lifecycle.instance}
						onBack={() => void navigate("sandboxes")}
						onJob={showJob}
					/>
				) : selected ? (
					<SettingsView
						jobs={inventory?.jobs ?? []}
						submitLibrary={submitLibrary}
						onJob={showJob}
						key={`${selected.name}-${selected.instance}`}
						data={selected}
						onScratch={() =>
							void transition({
								kind: "scratch",
								name: selected.name,
								instance: selected.instance,
							})
						}
						onModels={() => void openModels(selected.name)}
						onConnections={() => void openConnections(selected.name)}
						onCopySignIn={() =>
							void openLifecycle({
								name: selected.name,
								instance: selected.instance,
								action: "primary-import",
							})
						}
						onServiceSetup={(tab) =>
							void transition({ kind: "service-setup", data: selected, tab })
						}
						guard={guard}
						onBack={() => navigate("sandboxes")}
					/>
				) : page === "vms" ? (
					<ScratchInventory
						manage={(name, instance) =>
							void transition({
								kind: "scratch",
								name,
								instance,
								fromVMs: true,
							})
						}
					/>
				) : (
					<>
						{!(page === "requests" && activeRequest) ? (
							<header className="page-heading">
								<div>
									<h1>
										{page === "sandboxes"
											? "Sandboxes"
											: page === "library"
												? "Library"
												: page === "jobs"
													? "Jobs"
													: "Settings requests"}
									</h1>
									{page !== "sandboxes" ? (
										<p className="subtitle">
											{page === "requests"
												? "Review what your agents need, separately from your own settings drafts."
												: page === "jobs"
													? "Track operations and Factory container updates."
													: "Profiles, providers, skills and prompt add-ons."}
										</p>
									) : null}
								</div>
							</header>
						) : null}
						{page === "sandboxes" ? (
							<>
								{updates ? (
									<section
										className="factory-summary"
										aria-label="Factory-managed containers"
									>
										<div>
											{updates.available > 0 ? (
												<div>
													Factory container updates for {updates.available}{" "}
													{updates.available === 1 ? "sandbox" : "sandboxes"}
												</div>
											) : null}
											{updates.unknown > 0 ? (
												<div>
													Couldn’t check container updates for {updates.unknown}{" "}
													{updates.unknown === 1 ? "sandbox" : "sandboxes"}
												</div>
											) : null}
										</div>
										<button
											ref={reviewButton}
											type="button"
											onClick={() =>
												void transition({ kind: "factory-updates" })
											}
										>
											Review across all sandboxes
										</button>
									</section>
								) : null}
								<div className="table-tools">
									<label className="search-box">
										<Search size={21} />
										<input
											ref={sandboxSearch}
											aria-label="Find a sandbox"
											placeholder="Find a sandbox…"
											value={query}
											onChange={(event) => {
												setQuery(event.target.value);
												setSandboxPage(0);
											}}
										/>
									</label>
									<select
										aria-label="Sandbox state"
										value={filter}
										onChange={(event) => {
											setFilter(event.target.value);
											setSandboxPage(0);
										}}
									>
										<option value="all">All states</option>
										<option value="running">Running</option>
										<option value="stopped">Stopped</option>
									</select>
									<button
										type="button"
										onClick={() => void refresh(true)}
										disabled={loading}
									>
										<RefreshCw size={20} className={loading ? "spin" : ""} />
										Refresh
									</button>
								</div>
								{rows.length > 0 &&
									(pages > 1 || query || filter !== "all") && (
										<p role="status" className="quiet">
											{start + 1}–{Math.min(start + perPage, rows.length)} of{" "}
											{rows.length}{" "}
											{rows.length === 1 ? "sandbox" : "sandboxes"}
										</p>
									)}
								<div className="sandbox-table-wrap">
									<table className="sandbox-table">
										<thead>
											<tr>
												<th>Sandbox</th>
												<th>Agent / profile</th>
												<th>Status</th>
												<th>Actions</th>
											</tr>
										</thead>
										<tbody>
											{rows.slice(start, start + perPage).map((row) => (
												<tr key={row.name}>
													<td>
														<strong>{row.name}</strong>
														<code>{row.workspace}</code>
														{row.gateway_down && (
															<small className="row-error gateway-warning">
																<span>Network gateway offline</span>
																<button
																	type="button"
																	className="text-button"
																	disabled={row.client_busy}
																	onClick={() =>
																		void transition({
																			kind: "diagnostics",
																			name: row.name,
																		})
																	}
																>
																	Check connections
																</button>
															</small>
														)}
														{row.library_updates ? (
															<small>
																<button
																	type="button"
																	className="text-button"
																	onClick={() =>
																		void transition({
																			kind: "page",
																			page: "library",
																			updatesFor: row.name,
																		})
																	}
																>
																	Library updates ({row.library_updates})
																</button>
															</small>
														) : null}
														{row.error || row.client_error ? (
															<small className="row-error">
																{row.error || row.client_error}
															</small>
														) : null}
													</td>
													<td>
														{!row.agent
															? "Not configured"
															: row.agent === "pi"
																? "Pi"
																: row.agent === "opencode"
																	? "OpenCode"
																	: row.agent === "hermes"
																		? "Hermes"
																		: row.agent === "codex"
																			? "Codex"
																			: row.agent === "claude"
																				? "Claude Code"
																				: "Antigravity"}{" "}
														· {row.profile || row.engine}
													</td>
													<td>
														<span
															className={`sandbox-status ${running(row) ? "running" : ""}`}
														>
															<span />
															{row.creation
																? `Creation ${row.creation}`
																: running(row)
																	? "Running"
																	: row.status === "exited"
																		? "Stopped"
																		: row.status === "missing"
																			? "Saved only"
																			: row.status}
														</span>
														{row.client_busy ? (
															<small role="status">Working…</small>
														) : null}
													</td>
													<td>
														<div className="row-actions">
															{row.creation ? (
																<ActionMenu
																	name={row.name}
																	actions={[
																		{
																			label: "Refresh creation state",
																			onSelect: () => void refresh(),
																		},
																		...(row.creation_instance
																			? [
																					{
																						label:
																							"Delete incomplete creation…",
																						danger: true,
																						onSelect: () =>
																							setCleanupTarget({
																								kind: "incomplete",
																								name: row.name,
																								instance:
																									row.creation_instance as string,
																							}),
																					},
																				]
																			: []),
																		...(row.instance
																			? [
																					{
																						label: "Delete sandbox",
																						danger: true,
																						onSelect: () =>
																							void openLifecycle({
																								name: row.name,
																								instance: row.instance,
																								action: "delete",
																							}),
																					},
																				]
																			: []),
																	]}
																/>
															) : (
																<>
																	<button
																		type="button"
																		disabled={
																			sandboxOpen.openings[row.name]?.busy ||
																			row.client_busy
																		}
																		onClick={() =>
																			row.choose_model
																				? void openModels(
																						row.name,
																						row.instance,
																					)
																				: sandboxOpen.openDefault(row)
																		}
																		data-open-sandbox={row.name}
																	>
																		{sandboxOpen.openings[row.name]?.busy
																			? "Opening…"
																			: row.choose_model
																				? "Choose a model"
																				: "Open"}
																	</button>
																	<button
																		type="button"
																		disabled={row.client_busy}
																		onClick={() =>
																			void openLifecycle({
																				name: row.name,
																				action: running(row) ? "stop" : "start",
																			})
																		}
																	>
																		{running(row) ? "Stop" : "Start"}
																	</button>
																	<button
																		type="button"
																		onClick={() => openSettings(row)}
																		disabled={row.client_busy}
																	>
																		Settings
																	</button>
																	<ActionMenu
																		name={row.name}
																		actions={[
																			...(row.choose_model &&
																			row.agent !== "hermes"
																				? [
																						{
																							label:
																								"Open without choosing a model",
																							onSelect: () =>
																								sandboxOpen.openDefault(row),
																						},
																					]
																				: []),
																			...(row.instance
																				? [
																						{
																							label: "Activity",
																							onSelect: () => {
																								if (row.instance)
																									void transition({
																										kind: "activity",
																										name: row.name,
																										instance: row.instance,
																									});
																							},
																						},
																					]
																				: []),
																			{
																				label: "Troubleshooting",
																				onSelect: () => {
																					void transition({
																						kind: "diagnostics",
																						name: row.name,
																					});
																				},
																			},
																			{
																				label: "Copy settings",
																				onSelect: () => {
																					void openCreation(row.name);
																				},
																			},
																			...(row.instance && row.scratch_vm
																				? [
																						{
																							label: "Scratch VM…",
																							onSelect: () => {
																								if (row.instance)
																									void transition({
																										kind: "scratch",
																										name: row.name,
																										instance: row.instance,
																									});
																							},
																						},
																					]
																				: []),
																			...(row.instance
																				? [
																						{
																							label: "CLI commands",
																							onSelect: () => {
																								if (row.instance)
																									void transition({
																										kind: "cli-recipe",
																										name: row.name,
																										instance: row.instance,
																									});
																							},
																						},
																						{
																							label: "Install system packages",
																							onSelect: () => {
																								if (row.instance)
																									void transition({
																										kind: "packages",
																										name: row.name,
																										instance: row.instance,
																									});
																							},
																						},
																						{
																							label: "Saved service data",
																							onSelect: () => {
																								if (row.instance)
																									void transition({
																										kind: "service-data",
																										name: row.name,
																										instance: row.instance,
																									});
																							},
																						},
																						{
																							label:
																								"Transfer settings and chats",
																							onSelect: () => {
																								if (row.instance)
																									void transition({
																										kind: "transfers",
																										name: row.name,
																										instance: row.instance,
																									});
																							},
																						},
																					]
																				: []),
																			...(row.instance
																				? [
																						{
																							label:
																								"Continue in another sandbox",
																							onSelect: () => {
																								if (row.instance)
																									void transition({
																										kind: "chat-copy",
																										name: row.name,
																										instance: row.instance,
																									});
																							},
																						},
																					]
																				: []),
																			...(row.agent === "pi" ||
																			row.agent === "opencode" ||
																			row.agent === "hermes"
																				? [
																						{
																							label: "Models",
																							onSelect: () => {
																								void openModels(row.name);
																							},
																						},
																						{
																							label: "Model connections",
																							onSelect: () => {
																								void openConnections(row.name);
																							},
																						},
																						{
																							label: "Provider keys",
																							onSelect: () => {
																								void openConnections(
																									row.name,
																									"keys",
																								);
																							},
																						},
																					]
																				: []),
																			{
																				label: "Delete sandbox",
																				danger: true,
																				onSelect: () => {
																					void openLifecycle({
																						name: row.name,
																						action: "delete",
																					});
																				},
																			},
																		]}
																	/>
																</>
															)}
														</div>
													</td>
												</tr>
											))}
										</tbody>
									</table>
								</div>
								{pages > 1 && (
									<nav className="collection-pages" aria-label="Sandbox pages">
										<button
											type="button"
											disabled={currentPage === 0}
											onClick={() => setSandboxPage(currentPage - 1)}
										>
											Previous page
										</button>
										<span>
											Page {currentPage + 1} of {pages}
										</span>
										<button
											type="button"
											disabled={currentPage === pages - 1}
											onClick={() => setSandboxPage(currentPage + 1)}
										>
											Next page
										</button>
									</nav>
								)}
								{!rows.length ? (
									<div className="empty-section">
										{loading ? (
											<>
												<LoaderCircle className="spin" size={22} /> Reading
												saved sandboxes…
											</>
										) : !inventory ? (
											"Couldn’t load sandboxes. Choose Refresh to try again."
										) : filter !== "all" ? (
											"No sandboxes match these filters."
										) : query ? (
											"No sandboxes match your search."
										) : (
											"No saved sandboxes yet. Choose New sandbox to get started."
										)}
									</div>
								) : null}
								{requests.length ? requestList : null}
							</>
						) : page === "requests" ? (
							activeRequest ? (
								<RequestView
									key={`${activeRequest.name}-${activeRequest.id}`}
									name={activeRequest.name}
									requestId={activeRequest.id}
									onBack={() => void navigate("requests")}
									onJob={showJob}
									onSettings={() => {
										const row = inventory?.sandboxes.find(
											(row) => row.name === activeRequest.name,
										);
										if (row) void openSettings(row);
									}}
								/>
							) : (
								requestList
							)
						) : page === "jobs" ? (
							<JobsView
								onReviewContainers={() =>
									void transition({ kind: "factory-updates" })
								}
								onSavedActivity={(name) =>
									void transition({
										kind: "activity",
										name,
										instance: "",
										saved: true,
									})
								}
								onCreationSetup={openCreationSetup}
								onSkillDiscovery={(id) =>
									void transition({
										kind: "page",
										page: "library",
										skillDiscovery: id,
									})
								}
								onRequest={(name, id) => {
									void openRequest({ name, id });
								}}
							/>
						) : page === "library" ? (
							<LibraryView
								inventory={inventory}
								updatesFor={view.kind === "page" ? view.updatesFor : undefined}
								refresh={() => refresh(false, true)}
								reviewPackage={(name, skill) => {
									const row = inventory?.sandboxes.find((r) => r.name === name);
									if (!row?.instance) return;
									if (skill) void openSettings(row);
									else
										void openLifecycle({
											name,
											action: "rebuild",
											instance: row.instance,
										});
								}}
								key={
									view.kind === "page"
										? view.skillDiscovery || "library"
										: "library"
								}
								initialSkillDiscovery={
									view.kind === "page" ? view.skillDiscovery : undefined
								}
								guard={guard}
								submitLibrary={submitLibrary}
								pendingSubmission={librarySubmission}
								onJobs={() => void navigate("jobs")}
								onJob={showJob}
							/>
						) : null}
					</>
				)}
				{dashboard ? (
					<ReleaseNotes
						update={update}
						showSteps={!showUpdate && error !== disconnected}
					/>
				) : null}
			</main>
			{sandboxOpen.handoff ? (
				<TerminalDialog
					base={`/api/sandboxes/${encodeURIComponent(sandboxOpen.handoff.name)}`}
					instance={sandboxOpen.handoff.instance}
					action="saved-cli"
					onClose={sandboxOpen.dismissHandoff}
				/>
			) : null}
		</div>
	);
}
