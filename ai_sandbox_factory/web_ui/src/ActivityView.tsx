import {
	ArrowDown,
	ArrowUp,
	ChevronDown,
	ChevronLeft,
	ChevronRight,
	CircleCheck,
	CircleX,
	Info,
	Layers,
	List,
	Pause,
	Play,
	RefreshCw,
	ShieldAlert,
	X,
} from "lucide-react";
import {
	Fragment,
	useCallback,
	useEffect,
	useId,
	useMemo,
	useRef,
	useState,
} from "react";
import { api, sessionHeaders } from "./api";
import type {
	ActivityEvent,
	ActivitySandbox,
	ActivitySnapshot,
	ActivitySource,
} from "./types";
import "./ActivityView.css";

const PAGE_SIZE = 25;
const MAX_DISPLAY = 1000;

const OUTCOME_META = {
	allowed: { label: "Allowed", icon: CircleCheck },
	denied: { label: "Denied", icon: ShieldAlert },
	error: { label: "Error", icon: CircleX },
	info: { label: "Info", icon: Info },
} as const;

export function formatBytes(value: number | null): string {
	if (value === null || value < 0) return "—";
	if (value < 1024) return `${value} B`;
	if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KiB`;
	return `${(value / (1024 * 1024)).toFixed(1)} MiB`;
}

function formatTime(value: string): string {
	const parsed = Date.parse(value);
	if (Number.isNaN(parsed)) return value;
	return new Date(parsed).toLocaleTimeString();
}

function eventTimestamp(value: string): number {
	const parsed = Date.parse(value);
	return Number.isNaN(parsed) ? Number.NEGATIVE_INFINITY : parsed;
}

export function compareActivityByTime(
	a: ActivityEvent,
	b: ActivityEvent,
): number {
	return eventTimestamp(a.time) - eventTimestamp(b.time) || a.id - b.id;
}

const OUTCOME_PRIORITY: Record<ActivityEvent["outcome"], number> = {
	denied: 3,
	error: 2,
	allowed: 1,
	info: 0,
};

export interface ActivityGroup {
	key: string;
	events: ActivityEvent[];
	latest: ActivityEvent;
	totalBytes: number | null;
	sandboxes: string[];
	sources: string[];
	outcome: ActivityEvent["outcome"];
	counts: Record<ActivityEvent["outcome"], number>;
}

export function groupActivityByDestination(
	events: ActivityEvent[],
	sortDir: "desc" | "asc" = "desc",
): ActivityGroup[] {
	const map = new Map<string, ActivityEvent[]>();
	// Merged events are chronological. Visit each destination newest first
	// so Map insertion order also gives us the order of the group headers.
	for (let i = events.length - 1; i >= 0; i--) {
		const event = events[i];
		const key = event.destination || "—";
		const bucket = map.get(key);
		if (bucket) bucket.push(event);
		else map.set(key, [event]);
	}
	const groups: ActivityGroup[] = [];
	for (const [key, items] of map) {
		const latest = items[0];
		if (sortDir === "asc") items.reverse();
		let totalBytes: number | null = null;
		const counts: Record<ActivityEvent["outcome"], number> = {
			allowed: 0,
			denied: 0,
			error: 0,
			info: 0,
		};
		let worst: ActivityEvent["outcome"] = "info";
		const sandboxes = new Set<string>();
		const sources = new Set<string>();
		for (const item of items) {
			if (item.bytes !== null && item.bytes >= 0) {
				totalBytes = (totalBytes ?? 0) + item.bytes;
			}
			counts[item.outcome] += 1;
			if (OUTCOME_PRIORITY[item.outcome] > OUTCOME_PRIORITY[worst]) {
				worst = item.outcome;
			}
			if (item.sandbox) sandboxes.add(item.sandbox);
			if (item.source) sources.add(item.source);
		}
		groups.push({
			key,
			events: items,
			latest,
			totalBytes,
			sandboxes: [...sandboxes],
			sources: [...sources],
			outcome: worst,
			counts,
		});
	}
	return sortDir === "asc" ? groups.reverse() : groups;
}

export function activityPage(total: number, page: number) {
	const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
	const current = Math.min(page, pages - 1);
	const start = current * PAGE_SIZE;
	return { current, pages, start, end: Math.min(start + PAGE_SIZE, total) };
}

function ActivityPager({
	range,
	onPage,
	destination,
}: {
	range: ReturnType<typeof activityPage>;
	onPage: (page: number) => void;
	destination?: string;
}) {
	const { current, pages } = range;
	if (pages <= 1) return null;
	return (
		<nav
			className="activity-pager"
			aria-label={
				destination ? `Events for ${destination}` : "Activity pagination"
			}
		>
			<button
				type="button"
				className="activity-page-button"
				aria-label="Previous page"
				title="Previous page"
				disabled={current === 0}
				onClick={() => onPage(current - 1)}
			>
				<ChevronLeft size={18} aria-hidden="true" />
			</button>
			<span className="activity-page-label" role="status">
				Page {current + 1} of {pages}
			</span>
			<button
				type="button"
				className="activity-page-button"
				aria-label="Next page"
				title="Next page"
				disabled={current === pages - 1}
				onClick={() => onPage(current + 1)}
			>
				<ChevronRight size={18} aria-hidden="true" />
			</button>
		</nav>
	);
}

export function mergeActivityEvents(
	current: ActivityEvent[],
	incoming: ActivityEvent[],
	maxItems = MAX_DISPLAY,
): ActivityEvent[] {
	if (!incoming.length) return current;
	if (incoming.length === 1) {
		const event = incoming[0];
		if (current.some((row) => row.id === event.id)) return current;
		const last = current[current.length - 1];
		if (!last || compareActivityByTime(last, event) <= 0) {
			const next = current.slice(Math.max(0, current.length + 1 - maxItems));
			next.push(event);
			return next;
		}
	}
	const seen = new Set(current.map((event) => event.id));
	const added = incoming.filter((event) => {
		if (seen.has(event.id)) return false;
		seen.add(event.id);
		return true;
	});
	if (!added.length) return current;
	const merged = [...current, ...added].sort(compareActivityByTime);
	return merged.length > maxItems ? merged.slice(-maxItems) : merged;
}

export function parseSseBlock(
	block: string,
): { event: string; data: string } | null {
	let event = "message";
	const dataLines: string[] = [];
	for (const line of block.split(/\r?\n/)) {
		if (!line || line.startsWith(":")) continue;
		const colon = line.indexOf(":");
		const field = colon === -1 ? line : line.slice(0, colon);
		const value = colon === -1 ? "" : line.slice(colon + 1).replace(/^ /, "");
		if (field === "event") event = value;
		else if (field === "data") dataLines.push(value);
	}
	if (!dataLines.length) return null;
	return { event, data: dataLines.join("\n") };
}

function OutcomeBadge({ outcome }: { outcome: ActivityEvent["outcome"] }) {
	const meta = OUTCOME_META[outcome] || OUTCOME_META.info;
	const Icon = meta.icon;
	return (
		<span className="activity-outcome" data-outcome={outcome}>
			<Icon size={15} aria-hidden="true" />
			{meta.label}
		</span>
	);
}

function ActivityNotice({
	message,
	label,
	alert = false,
}: {
	message: string;
	label: string;
	alert?: boolean;
}) {
	const [dismissed, setDismissed] = useState("");
	if (!message || dismissed === message) return null;
	return (
		<div
			className="notice navigation-notice dismissible-notice"
			role={alert ? "alert" : "status"}
		>
			<span>{message}</span>
			<button
				type="button"
				className="dismiss-notice"
				aria-label={label}
				onClick={() => setDismissed(message)}
			>
				<X size={18} aria-hidden="true" />
			</button>
		</div>
	);
}

export function ActivityView() {
	const headingId = useId();
	const detailTitleId = useId();
	const [events, setEvents] = useState<ActivityEvent[]>([]);
	const [sandboxes, setSandboxes] = useState<ActivitySandbox[]>([]);
	const [sources, setSources] = useState<ActivitySource[]>([]);
	const [unrestricted, setUnrestricted] = useState<string[]>([]);
	const [streamErrors, setStreamErrors] = useState<string[]>([]);
	const [connection, setConnection] = useState<"connecting" | "live" | "error">(
		"connecting",
	);
	const [notice, setNotice] = useState("");
	const [paused, setPaused] = useState(false);
	const [sandboxFilter, setSandboxFilter] = useState("");
	const [sourceFilter, setSourceFilter] = useState("");
	const [outcomeFilter, setOutcomeFilter] = useState("");
	const [query, setQuery] = useState("");
	const [sortDir, setSortDir] = useState<"desc" | "asc">("desc");
	const [grouped, setGrouped] = useState(true);
	const [expandedPages, setExpandedPages] = useState(
		() => new Map<string, number>(),
	);
	const [page, setPage] = useState(0);
	const [reconnectKey, setReconnectKey] = useState(0);
	const [selected, setSelected] = useState<ActivityEvent | null>(null);
	const detailDialog = useRef<HTMLDialogElement>(null);
	const sortButton = useRef<HTMLButtonElement>(null);
	const detailTrigger = useRef<HTMLButtonElement | null>(null);
	const pausedRef = useRef(paused);
	pausedRef.current = paused;
	const pendingQueue = useRef<ActivityEvent[]>([]);

	const sourceLabels = useMemo(
		() => Object.fromEntries(sources.map((row) => [row.id, row.label])),
		[sources],
	);

	const applySnapshot = useCallback((snapshot: ActivitySnapshot) => {
		setSandboxes(snapshot.sandboxes);
		setSources(snapshot.sources);
		setUnrestricted(snapshot.unrestricted);
		setStreamErrors(snapshot.errors);
		if (pausedRef.current) {
			pendingQueue.current = mergeActivityEvents(
				pendingQueue.current,
				snapshot.events,
			);
			return;
		}
		setEvents((current) => mergeActivityEvents(current, snapshot.events));
	}, []);

	useEffect(() => {
		if (!paused && pendingQueue.current.length) {
			const buffered = pendingQueue.current;
			pendingQueue.current = [];
			setEvents((current) => mergeActivityEvents(current, buffered));
		}
	}, [paused]);

	useEffect(() => {
		const controller = new AbortController();
		if (reconnectKey) setNotice("");
		let retryTimer: number | undefined;
		let cancelled = false;
		async function connect() {
			if (cancelled) return;
			setConnection("connecting");
			try {
				const response = await fetch("/api/activity/stream?limit=500", {
					method: "GET",
					headers: {
						Accept: "text/event-stream",
						...sessionHeaders(),
					},
					cache: "no-store",
					signal: controller.signal,
				});
				if (!response.ok || !response.body) {
					const fallback = await api<ActivitySnapshot>(
						"/api/activity?limit=500",
						undefined,
						controller.signal,
					);
					applySnapshot(fallback);
					throw new Error(
						`Live stream unavailable (HTTP ${response.status}). Showing the latest snapshot.`,
					);
				}
				setNotice("");
				setConnection("live");
				const reader = response.body.getReader();
				const decoder = new TextDecoder();
				let buffer = "";
				while (!cancelled) {
					const { done, value } = await reader.read();
					if (done) break;
					buffer += decoder.decode(value, { stream: true });
					const blocks = buffer.split(/\r?\n\r?\n/);
					buffer = blocks.pop() ?? "";
					for (const block of blocks) {
						const parsed = parseSseBlock(block);
						if (!parsed) continue;
						try {
							const payload = JSON.parse(parsed.data);
							if (parsed.event === "snapshot") {
								applySnapshot(payload as ActivitySnapshot);
							} else if (parsed.event === "status") {
								setSandboxes(payload.sandboxes || []);
								setUnrestricted(payload.unrestricted || []);
								setStreamErrors(payload.errors || []);
							} else if (parsed.event === "activity") {
								const item = payload as ActivityEvent;
								if (pausedRef.current) {
									pendingQueue.current = mergeActivityEvents(
										pendingQueue.current,
										[item],
									);
								} else {
									setEvents((current) => mergeActivityEvents(current, [item]));
								}
							}
						} catch {
							// Ignore malformed stream frames rather than disrupting live view.
						}
					}
				}
				if (!cancelled) {
					setConnection("error");
					setNotice(
						"Live activity stream disconnected. Reconnecting automatically.",
					);
					retryTimer = window.setTimeout(connect, 3000);
				}
			} catch (error) {
				if (cancelled || controller.signal.aborted) return;
				setConnection("error");
				setNotice(
					error instanceof Error
						? error.message
						: "Could not connect to the live activity stream.",
				);
				retryTimer = window.setTimeout(connect, 5000);
			}
		}

		void connect();
		return () => {
			cancelled = true;
			controller.abort();
			if (retryTimer !== undefined) window.clearTimeout(retryTimer);
		};
	}, [applySnapshot, reconnectKey]);

	useEffect(() => {
		const dialog = detailDialog.current;
		if (!dialog) return;
		if (selected) {
			if (!dialog.open) dialog.showModal();
		} else {
			if (dialog.open) dialog.close();
			const trigger = detailTrigger.current;
			detailTrigger.current = null;
			if (trigger) {
				(trigger.isConnected ? trigger : sortButton.current)?.focus();
			}
		}
	}, [selected]);

	const filtered = useMemo(() => {
		const needle = query.trim().toLocaleLowerCase();
		return events.filter((event) => {
			if (sandboxFilter && event.sandbox !== sandboxFilter) return false;
			if (sourceFilter && event.source !== sourceFilter) return false;
			if (outcomeFilter && event.outcome !== outcomeFilter) return false;
			if (needle) {
				const haystack = [
					event.sandbox,
					event.agent,
					event.source,
					event.outcome,
					event.method,
					event.destination,
					String(event.status ?? ""),
					event.request_id,
					event.detail,
				]
					.join(" ")
					.toLocaleLowerCase();
				if (!haystack.includes(needle)) return false;
			}
			return true;
		});
	}, [events, sandboxFilter, sourceFilter, outcomeFilter, query]);

	const groups = useMemo(
		() => (grouped ? groupActivityByDestination(filtered, sortDir) : []),
		[filtered, grouped, sortDir],
	);
	const totalItems = grouped ? groups.length : filtered.length;
	const range = activityPage(totalItems, page);
	const visibleGroups = groups.slice(range.start, range.end);
	const visibleRows = grouped
		? []
		: sortDir === "desc"
			? filtered
					.slice(totalItems - range.end, totalItems - range.start)
					.reverse()
			: filtered.slice(range.start, range.end);

	function setGroupPage(key: string, index?: number) {
		setExpandedPages((current) => {
			const next = new Map(current);
			if (index === undefined) next.delete(key);
			else next.set(key, index);
			return next;
		});
	}

	function renderEvent(row: ActivityEvent) {
		return (
			<tr key={row.id} className={grouped ? "activity-child-row" : undefined}>
				<td className="activity-time">
					<span className={grouped ? "activity-child-time" : undefined}>
						{formatTime(row.time)}
					</span>
				</td>
				<td className="activity-sandbox">{row.sandbox}</td>
				<td className="activity-source">
					{sourceLabels[row.source] || row.source}
				</td>
				<td className="activity-destination">
					{row.method && <span className="activity-method">{row.method}</span>}
					{(grouped && row.detail) || row.destination || "—"}
				</td>
				<td className="activity-outcome">
					<OutcomeBadge outcome={row.outcome} />
				</td>
				<td className="activity-status">{row.status ?? "—"}</td>
				<td className="activity-bytes">{formatBytes(row.bytes)}</td>
				<td className="activity-action">
					<button
						type="button"
						onClick={(event) => {
							detailTrigger.current = event.currentTarget;
							setSelected(row);
						}}
					>
						View
					</button>
				</td>
			</tr>
		);
	}
	const displayState = paused ? "paused" : connection;
	const stateLabel =
		displayState === "paused"
			? `Paused${pendingQueue.current.length ? ` · ${pendingQueue.current.length} queued` : ""}`
			: displayState === "error"
				? "Disconnected"
				: displayState === "connecting"
					? "Connecting…"
					: "";

	return (
		<section aria-labelledby={headingId} className="activity-view">
			<h2 id={headingId} className="visually-hidden">
				Live external activity
			</h2>

			<ActivityNotice
				key={reconnectKey}
				label="Dismiss activity notice"
				alert
				message={notice}
			/>
			<ActivityNotice
				label="Dismiss networking notice"
				message={
					unrestricted.length
						? `Unrestricted networking bypasses the egress gateway for ${unrestricted.join(", ")}. Direct traffic from those containers does not appear here.`
						: ""
				}
			/>
			<ActivityNotice
				label="Dismiss monitoring notice"
				message={
					streamErrors.length
						? `Some sandboxes could not be monitored: ${streamErrors.join(" · ")}`
						: ""
				}
			/>

			<div className="activity-toolbar">
				<label>
					<span>Search activity</span>
					<input
						type="search"
						placeholder="Host, method, route or request ID…"
						value={query}
						onChange={(event) => {
							setQuery(event.target.value);
							setPage(0);
						}}
					/>
				</label>
				<label>
					<span>Sandbox</span>
					<select
						value={sandboxFilter}
						onChange={(event) => {
							setSandboxFilter(event.target.value);
							setPage(0);
						}}
					>
						<option value="">All sandboxes</option>
						{sandboxes.map((row) => (
							<option key={row.name} value={row.name}>
								{row.name} ({row.status})
							</option>
						))}
					</select>
				</label>
				<label>
					<span>Source</span>
					<select
						value={sourceFilter}
						onChange={(event) => {
							setSourceFilter(event.target.value);
							setPage(0);
						}}
					>
						<option value="">All sources</option>
						{sources.map((row) => (
							<option key={row.id} value={row.id}>
								{row.label}
							</option>
						))}
					</select>
				</label>
				<label>
					<span>Outcome</span>
					<select
						value={outcomeFilter}
						onChange={(event) => {
							setOutcomeFilter(event.target.value);
							setPage(0);
						}}
					>
						<option value="">All outcomes</option>
						<option value="allowed">Allowed</option>
						<option value="denied">Denied</option>
						<option value="error">Error</option>
						<option value="info">Info</option>
					</select>
				</label>
				<div className="activity-actions">
					<button
						type="button"
						aria-label="Group by destination"
						aria-pressed={grouped}
						onClick={() => {
							setGrouped((current) => !current);
							setPage(0);
						}}
					>
						{grouped ? (
							<>
								<Layers size={16} aria-hidden="true" />
								Grouped
							</>
						) : (
							<>
								<List size={16} aria-hidden="true" />
								Flat
							</>
						)}
					</button>
					<button
						type="button"
						onClick={() => setPaused((current) => !current)}
					>
						{paused ? (
							<>
								<Play size={16} aria-hidden="true" />
								Resume
							</>
						) : (
							<>
								<Pause size={16} aria-hidden="true" />
								Pause
							</>
						)}
					</button>
					{connection === "error" ? (
						<button
							type="button"
							onClick={() => {
								setReconnectKey((key) => key + 1);
							}}
						>
							<RefreshCw size={16} aria-hidden="true" />
							Reconnect
						</button>
					) : null}
				</div>
			</div>

			{stateLabel ? (
				<div className="activity-status-bar">
					<span className="activity-connection" data-state={displayState}>
						{stateLabel}
					</span>
				</div>
			) : null}

			<div className="table-wrap activity-table">
				<table aria-label="External connections and interactions">
					<thead>
						<tr>
							<th
								scope="col"
								className="activity-time"
								aria-sort={sortDir === "desc" ? "descending" : "ascending"}
							>
								<button
									type="button"
									ref={sortButton}
									className="activity-sort-button"
									aria-label={
										sortDir === "desc"
											? "Time, newest first. Activate to sort oldest first."
											: "Time, oldest first. Activate to sort newest first."
									}
									onClick={() => {
										setSortDir((current) =>
											current === "desc" ? "asc" : "desc",
										);
										setPage(0);
									}}
								>
									Time
									{sortDir === "desc" ? (
										<ArrowDown size={14} aria-hidden="true" />
									) : (
										<ArrowUp size={14} aria-hidden="true" />
									)}
								</button>
							</th>
							<th scope="col" className="activity-sandbox">
								Sandbox
							</th>
							<th scope="col" className="activity-source">
								Source
							</th>
							<th scope="col">Destination</th>
							<th scope="col" className="activity-outcome">
								Outcome
							</th>
							<th scope="col" className="activity-status">
								Response
							</th>
							<th scope="col" className="activity-bytes">
								Bytes
							</th>
							<th scope="col" className="activity-action">
								Details
							</th>
						</tr>
					</thead>
					<tbody>
						{visibleGroups.map((group) => {
							const groupPage = expandedPages.get(group.key);
							const expanded = groupPage !== undefined;
							const toggle = () =>
								setGroupPage(group.key, expanded ? undefined : 0);
							const children = activityPage(
								group.events.length,
								groupPage ?? 0,
							);
							const mixedNote =
								group.counts.denied || group.counts.error
									? [
											group.counts.allowed
												? `${group.counts.allowed} allowed`
												: "",
											group.counts.denied
												? `${group.counts.denied} denied`
												: "",
											group.counts.error ? `${group.counts.error} error` : "",
										]
											.filter(Boolean)
											.join(", ")
									: undefined;
							return (
								<Fragment key={group.key}>
									<tr
										className={
											expanded
												? "activity-group-row is-expanded"
												: "activity-group-row"
										}
									>
										<td className="activity-time">
											<button
												type="button"
												className="activity-time-toggle"
												aria-expanded={expanded}
												aria-label={
													expanded
														? `Collapse ${group.key}`
														: `Expand ${group.key}`
												}
												onClick={toggle}
											>
												{expanded ? (
													<ChevronDown size={15} aria-hidden="true" />
												) : (
													<ChevronRight size={15} aria-hidden="true" />
												)}
												<span>{formatTime(group.latest.time)}</span>
											</button>
										</td>
										<td className="activity-sandbox">
											{group.sandboxes.length === 1
												? group.sandboxes[0]
												: `${group.sandboxes.length} sandboxes`}
										</td>
										<td className="activity-source">
											{group.sources.length === 1
												? sourceLabels[group.sources[0]] || group.sources[0]
												: `${group.sources.length} sources`}
										</td>
										<td className="activity-destination">
											<button
												type="button"
												className="activity-accordion-toggle"
												aria-expanded={expanded}
												onClick={toggle}
											>
												<span className="activity-group-dest">{group.key}</span>
												<span
													className="activity-count-badge"
													title={`${group.events.length} ${group.events.length === 1 ? "connection" : "connections"}`}
												>
													{group.events.length}
												</span>
											</button>
										</td>
										<td className="activity-outcome" title={mixedNote}>
											<OutcomeBadge outcome={group.outcome} />
										</td>
										<td className="activity-status">
											{group.events.length === 1
												? (group.latest.status ?? "—")
												: "—"}
										</td>
										<td className="activity-bytes">
											{formatBytes(group.totalBytes)}
										</td>
										<td className="activity-action">—</td>
									</tr>
									{expanded && children.pages > 1 && (
										<tr>
											<td colSpan={8}>
												<ActivityPager
													range={children}
													destination={group.key}
													onPage={(index) => setGroupPage(group.key, index)}
												/>
											</td>
										</tr>
									)}
									{expanded &&
										group.events
											.slice(children.start, children.end)
											.map(renderEvent)}
								</Fragment>
							);
						})}
						{visibleRows.map(renderEvent)}
						{!totalItems && (
							<tr>
								<td colSpan={8}>
									{events.length
										? "No events match the current filters."
										: connection === "connecting"
											? "Connecting to activity streams…"
											: connection === "error"
												? "Activity unavailable. Choose Reconnect to try again."
												: "No external activity captured yet. Start a restricted sandbox to see gateway and companion connections here."}
								</td>
							</tr>
						)}
					</tbody>
				</table>
			</div>

			<div className="activity-footer">
				<ActivityPager range={range} onPage={setPage} />
				<span className="activity-count" role="status">
					{totalItems ? `${range.start + 1}–${range.end}` : "0"} of {totalItems}{" "}
					{grouped
						? `${totalItems === 1 ? "destination" : "destinations"} (${filtered.length} ${filtered.length === 1 ? "event" : "events"})`
						: "events"}
				</span>
			</div>

			<dialog
				ref={detailDialog}
				className="modal collection-details"
				aria-labelledby={detailTitleId}
				onCancel={(event) => {
					event.preventDefault();
					setSelected(null);
				}}
				onClose={() => setSelected(null)}
			>
				<header className="modal-heading">
					<h2 id={detailTitleId}>Activity details</h2>
					<button
						type="button"
						className="icon-button"
						aria-label="Close activity details"
						onClick={() => setSelected(null)}
					>
						<X size={18} aria-hidden="true" />
					</button>
				</header>
				<div className="modal-body">
					{selected ? (
						<dl className="activity-detail-list">
							<dt>Time</dt>
							<dd>{selected.time}</dd>
							<dt>Sandbox</dt>
							<dd>
								{selected.sandbox} ({selected.agent})
							</dd>
							<dt>Source</dt>
							<dd>{sourceLabels[selected.source] || selected.source}</dd>
							<dt>Container</dt>
							<dd>{selected.container}</dd>
							<dt>Outcome</dt>
							<dd>
								<OutcomeBadge outcome={selected.outcome} />
							</dd>
							<dt>Method</dt>
							<dd>{selected.method || "—"}</dd>
							<dt>Destination</dt>
							<dd className="activity-destination">
								{selected.destination || "—"}
							</dd>
							<dt>HTTP status</dt>
							<dd>{selected.status ?? "—"}</dd>
							<dt>Duration</dt>
							<dd>
								{selected.duration_ms !== null
									? `${selected.duration_ms} ms`
									: "—"}
							</dd>
							<dt>Bytes</dt>
							<dd>{formatBytes(selected.bytes)}</dd>
							<dt>Request ID</dt>
							<dd>{selected.request_id || "—"}</dd>
							<dt>Details</dt>
							<dd>{selected.detail || "—"}</dd>
						</dl>
					) : null}
				</div>
			</dialog>
		</section>
	);
}
