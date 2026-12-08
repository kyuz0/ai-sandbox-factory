import {
	Bell,
	BookOpen,
	Boxes,
	Ellipsis,
	Info,
	ListTodo,
	LoaderCircle,
	Monitor,
	Plus,
	RefreshCw,
	Search,
	Settings,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, pair, signOut } from "./api";
import { ConnectionsView } from "./ConnectionsView";
import { CreationView } from "./CreationView";
import { JobsView } from "./JobsView";
import { type LifecycleAction, LifecycleView } from "./LifecycleView";
import { ModelsView } from "./ModelsView";
import { RequestView } from "./RequestView";
import { SettingsView } from "./SettingsView";
import type { Inventory, Sandbox, SettingsData } from "./types";

type Page = "sandboxes" | "library" | "jobs" | "app-settings" | "requests";
const navigation = [
	{ id: "sandboxes", label: "Sandboxes", icon: Boxes },
	{ id: "library", label: "Library", icon: BookOpen },
	{ id: "jobs", label: "Jobs", icon: ListTodo },
	{ id: "app-settings", label: "App settings", icon: Settings },
] as const;
const running = (row: Sandbox) => row.status === "running";

export function App() {
	const [inventory, setInventory] = useState<Inventory | null>(null);
	const [page, setPage] = useState<Page>("sandboxes");
	const [activeRequest, setActiveRequest] = useState<{
		name: string;
		id: string;
	} | null>(null);
	const [selected, setSelected] = useState<SettingsData | null>(null);
	const [creation, setCreation] = useState<{ source: string } | null>(null);
	const [modelsName, setModelsName] = useState<string | null>(null);
	const [connectionsName, setConnectionsName] = useState<string | null>(null);
	const [connectionsMode, setConnectionsMode] = useState<"hosted" | "keys">(
		"hosted",
	);
	const [lifecycle, setLifecycle] = useState<{
		name: string;
		action: LifecycleAction;
	} | null>(null);
	const [query, setQuery] = useState("");
	const [filter, setFilter] = useState("all");
	const [error, setError] = useState("");
	const [loading, setLoading] = useState(true);
	const [note, setNote] = useState("");
	const guard = useRef<(() => Promise<void>) | null>(null);
	const request = useRef(0);
	const selectionRequest = useRef(0);

	const refresh = useCallback(async () => {
		const identity = ++request.current;
		setLoading(true);
		try {
			const value = await api<Inventory>("/api/inventory");
			if (identity === request.current) {
				setInventory(value);
				setError("");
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
				if (active) return refresh();
			})
			.catch((reason) => {
				if (active) {
					setError(String(reason));
					setLoading(false);
				}
			});
		return () => {
			active = false;
			request.current += 1;
		};
	}, [refresh]);

	const connected = inventory !== null;
	useEffect(() => {
		if (!connected) return;
		const timer = setInterval(() => void refresh(), 5000);
		return () => clearInterval(timer);
	}, [connected, refresh]);

	async function navigate(next: Page) {
		const owner = ++selectionRequest.current;
		try {
			if (guard.current) await guard.current();
			if (owner !== selectionRequest.current) return;
			guard.current = null;
			setSelected(null);
			setCreation(null);
			setModelsName(null);
			setConnectionsName(null);
			setActiveRequest(null);
			setLifecycle(null);
			setPage(next);
			setNote("");
		} catch (reason) {
			if (owner === selectionRequest.current)
				setNote(
					`Navigation paused to keep your edits. Use Retry saving or Save as new draft in the current form. ${reason instanceof Error ? reason.message : String(reason)}`,
				);
		}
	}

	async function openCreation(source = "") {
		const owner = ++selectionRequest.current;
		try {
			if (guard.current) await guard.current();
			if (owner !== selectionRequest.current) return;
			guard.current = null;
			setSelected(null);
			setModelsName(null);
			setConnectionsName(null);
			setLifecycle(null);
			setActiveRequest(null);
			setCreation({ source });
			setPage("sandboxes");
			setNote("");
		} catch (reason) {
			if (owner === selectionRequest.current)
				setNote(
					`Keep your current edits by retrying their save before opening another form. ${reason}`,
				);
		}
	}

	async function openModels(name: string) {
		const owner = ++selectionRequest.current;
		try {
			if (guard.current) await guard.current();
			if (owner !== selectionRequest.current) return;
			guard.current = null;
			setSelected(null);
			setCreation(null);
			setLifecycle(null);
			setActiveRequest(null);
			setModelsName(name);
			setConnectionsName(null);
			setPage("sandboxes");
			setNote("");
		} catch (reason) {
			if (owner === selectionRequest.current)
				setNote(`Save your current draft before opening Models. ${reason}`);
		}
	}

	async function openConnections(
		name: string,
		mode: "hosted" | "keys" = "hosted",
	) {
		const owner = ++selectionRequest.current;
		try {
			if (guard.current) await guard.current();
			if (owner !== selectionRequest.current) return;
			guard.current = null;
			setSelected(null);
			setCreation(null);
			setModelsName(null);
			setLifecycle(null);
			setActiveRequest(null);
			setConnectionsName(name);
			setConnectionsMode(mode);
			setPage("sandboxes");
			setNote("");
		} catch (reason) {
			if (owner === selectionRequest.current)
				setNote(
					`Keep your current form before opening model connections. ${reason}`,
				);
		}
	}

	async function openSettings(row: Sandbox) {
		const identity = ++selectionRequest.current;
		try {
			const settings = await api<SettingsData>(
				`/api/sandboxes/${encodeURIComponent(row.name)}/settings`,
			);
			if (identity === selectionRequest.current) {
				setSelected(settings);
				setNote("");
			}
		} catch (reason) {
			if (identity === selectionRequest.current)
				setError(reason instanceof Error ? reason.message : String(reason));
		}
	}

	const requests =
		inventory?.sandboxes.filter((row) => row.request.attention) || [];
	const rows = (inventory?.sandboxes || []).filter(
		(row) =>
			`${row.name} ${row.workspace} ${row.profile}`
				.toLocaleLowerCase()
				.includes(query.toLocaleLowerCase()) &&
			(filter === "all" ||
				(filter === "running" ? running(row) : !running(row))),
	);
	const requestList = (
		<section className="requests-list">
			<h2>Needs your review</h2>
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
									setActiveRequest({ name: row.name, id: row.request.id });
									setPage("requests");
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
					<span>
						Local computer<small>Prototype</small>
					</span>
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
					{page === "sandboxes" &&
					!selected &&
					!creation &&
					!modelsName &&
					!connectionsName ? (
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
				{error ? (
					<div className="error" role="alert">
						<Info size={22} />
						<span>{error}</span>
						<button type="button" onClick={refresh}>
							Retry
						</button>
					</div>
				) : null}
				{note ? (
					<div className="notice" role="status">
						{note}
						<button
							type="button"
							className="text-button"
							onClick={() => setNote("")}
						>
							Dismiss
						</button>
					</div>
				) : null}
				{connectionsName ? (
					<ConnectionsView
						key={`${connectionsMode}:${connectionsName}`}
						name={connectionsName}
						mode={connectionsMode}
						onOther={() =>
							void openConnections(
								connectionsName,
								connectionsMode === "keys" ? "hosted" : "keys",
							)
						}
						guard={guard}
						onBack={() => void navigate("sandboxes")}
						onJob={() => {
							guard.current = null;
							selectionRequest.current += 1;
							setConnectionsName(null);
							setPage("jobs");
							void refresh();
						}}
					/>
				) : modelsName ? (
					<ModelsView
						key={modelsName}
						name={modelsName}
						guard={guard}
						onConnections={() => void openConnections(modelsName)}
						onBack={() => void navigate("sandboxes")}
						onJob={() => {
							guard.current = null;
							selectionRequest.current += 1;
							setModelsName(null);
							setPage("jobs");
							void refresh();
						}}
					/>
				) : creation ? (
					<CreationView
						key={creation.source}
						source={creation.source}
						guard={guard}
						onBack={() => void navigate("sandboxes")}
						onJob={() => {
							guard.current = null;
							selectionRequest.current += 1;
							setCreation(null);
							setPage("jobs");
							void refresh();
						}}
					/>
				) : lifecycle ? (
					<LifecycleView
						key={`${lifecycle.name}-${lifecycle.action}`}
						name={lifecycle.name}
						action={lifecycle.action}
						onBack={() => setLifecycle(null)}
						onJob={() => {
							setLifecycle(null);
							setPage("jobs");
							void refresh();
						}}
					/>
				) : selected ? (
					<SettingsView
						onJob={() => {
							guard.current = null;
							selectionRequest.current += 1;
							setSelected(null);
							setPage("jobs");
							void refresh();
						}}
						key={`${selected.name}-${selected.instance}`}
						data={selected}
						onModels={() => void openModels(selected.name)}
						onConnections={() => void openConnections(selected.name)}
						guard={guard}
						onBack={() => navigate("sandboxes")}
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
													: page === "requests"
														? "Settings requests"
														: "App settings"}
									</h1>
									<p className="subtitle">
										{page === "sandboxes"
											? "Create, open and manage your isolated workspaces."
											: page === "requests"
												? "Review what your agents need, separately from your own settings drafts."
												: page === "jobs"
													? "Track operations started from this web manager."
													: page === "library"
														? "Profiles, providers, skills and prompt add-ons."
														: "Your local Factory web connection."}
									</p>
								</div>
							</header>
						) : null}
						{page === "sandboxes" ? (
							<>
								<div className="table-tools">
									<label className="search-box">
										<Search size={21} />
										<input
											aria-label="Find a sandbox"
											placeholder="Find a sandbox…"
											value={query}
											onChange={(event) => setQuery(event.target.value)}
										/>
									</label>
									<select
										aria-label="Sandbox state"
										value={filter}
										onChange={(event) => setFilter(event.target.value)}
									>
										<option value="all">All states</option>
										<option value="running">Running</option>
										<option value="stopped">Stopped</option>
									</select>
									<button type="button" onClick={refresh} disabled={loading}>
										<RefreshCw size={20} className={loading ? "spin" : ""} />
										Refresh
									</button>
								</div>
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
											{rows.map((row) => (
												<tr key={row.name}>
													<td>
														<strong>{row.name}</strong>
														<code>{row.workspace}</code>
														{row.error ? (
															<small className="row-error">{row.error}</small>
														) : null}
													</td>
													<td>
														{row.agent === "pi"
															? "Pi"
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
													</td>
													<td>
														<div className="row-actions">
															<button
																type="button"
																onClick={() =>
																	setLifecycle({
																		name: row.name,
																		action: "open",
																	})
																}
															>
																Open
															</button>
															<button
																type="button"
																onClick={() =>
																	setLifecycle({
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
															>
																Settings
															</button>
															<details className="row-menu">
																<summary
																	aria-label={`More actions for ${row.name}`}
																>
																	<Ellipsis size={23} />
																</summary>
																<button
																	type="button"
																	onClick={() => void openCreation(row.name)}
																>
																	Copy settings
																</button>
																{row.agent === "pi" ? (
																	<button
																		type="button"
																		onClick={() => void openModels(row.name)}
																	>
																		Models
																	</button>
																) : null}
																{row.agent === "pi" ? (
																	<button
																		type="button"
																		onClick={() =>
																			void openConnections(row.name)
																		}
																	>
																		Model connections
																	</button>
																) : null}
																{row.agent === "pi" ? (
																	<button
																		type="button"
																		onClick={() =>
																			void openConnections(row.name, "keys")
																		}
																	>
																		Provider keys
																	</button>
																) : null}
																<button
																	type="button"
																	onClick={() =>
																		setLifecycle({
																			name: row.name,
																			action: "delete",
																		})
																	}
																>
																	Delete sandbox
																</button>
															</details>
														</div>
													</td>
												</tr>
											))}
										</tbody>
									</table>
								</div>
								{!rows.length ? (
									<div className="empty-section">
										{loading ? (
											<>
												<LoaderCircle className="spin" size={22} /> Reading
												saved sandboxes…
											</>
										) : query ? (
											"No sandboxes match your search."
										) : (
											"No saved sandboxes in this Factory state root. Choose New sandbox to create one."
										)}
									</div>
								) : null}
								{requestList}
							</>
						) : page === "requests" ? (
							activeRequest ? (
								<RequestView
									key={`${activeRequest.name}-${activeRequest.id}`}
									name={activeRequest.name}
									requestId={activeRequest.id}
									onBack={() => setActiveRequest(null)}
									onJob={() => {
										setActiveRequest(null);
										setPage("jobs");
										void refresh();
									}}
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
								onRequest={(name, id) => {
									setActiveRequest({ name, id });
									setPage("requests");
								}}
							/>
						) : page === "library" ? (
							<section className="empty-section">
								<BookOpen size={30} />
								<h2>Library management is available in the terminal</h2>
								<p>
									This prototype focuses on live sandboxes, recoverable settings
									drafts and combined review. Installed packages and profiles
									are kept.
								</p>
							</section>
						) : (
							<section className="form-section">
								<h2>Paired with this computer</h2>
								<p>
									Private drafts stay on the host. Signing out does not discard
									them or stop your sandboxes.
								</p>
								<button
									type="button"
									onClick={() =>
										signOut()
											.then(() => {
												request.current += 1;
												setInventory(null);
												setError(
													"Signed out. Open a fresh Factory web link to reconnect.",
												);
											})
											.catch((reason) => setError(String(reason)))
									}
								>
									Sign out of this browser
								</button>
							</section>
						)}
					</>
				)}
				{!selected && inventory?.preview ? (
					<div className="prototype-note">
						<Info size={18} />
						<span>{inventory.preview}</span>
					</div>
				) : null}
			</main>
		</div>
	);
}
