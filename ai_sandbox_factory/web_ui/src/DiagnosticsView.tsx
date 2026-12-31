import {
	ArrowLeft,
	CircleAlert,
	CircleHelp,
	CirclePause,
	CirclePlay,
	Info,
	LoaderCircle,
	RefreshCw,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { CollectionTable } from "./CollectionTable";
import type { LifecycleAction } from "./LifecycleView";
import { MaintenanceActions } from "./MaintenanceActions";
import { Tabs } from "./Tabs";
import { useActionError } from "./useActionError";
import type { Opening } from "./useSandboxOpen";
import "./DiagnosticsView.css";

interface Container {
	name: string;
	role: string;
	status: string;
	purpose: string;
}
interface Diagnostics {
	name: string;
	instance: string;
	engine: string;
	containers: Container[] | null;
	inspection_error: string;
	alerts: {
		title: string;
		description: string;
		action: string;
		blocking: boolean;
	}[];
	request_id: string;
	profile: {
		name: string;
		description: string;
		information: [string, string][];
		information_error: string;
		guide: string;
		guide_error: string;
	};
}
interface LogResult {
	instance: string;
	container: string;
	container_id: string;
	tail: number;
	exit_status: number;
	truncated: boolean;
	display_bytes: number;
	omitted_partial_line?: boolean;
	lookup_output?: string;
	lookup_truncated?: boolean;
	output: string;
}
const areas = [
	"Containers",
	"Logs",
	"Profile",
	"Alerts",
	"Maintenance",
] as const;
type Area = (typeof areas)[number];

interface Health {
	checks: string[];
	issues: string[];
	repair: string[];
}

function HealthCheck({
	base,
	instance,
	onRepair,
}: {
	base: string;
	instance: string;
	onRepair: () => void;
}) {
	const [result, setResult] = useState<Health | null>(null);
	const [pending, setPending] = useState(false);
	const [error, setError, errorRef] = useActionError<HTMLDivElement>();
	async function diagnose() {
		setPending(true);
		setError("");
		setResult(null);
		try {
			setResult(await api<Health>(`${base}/diagnose`, { instance }));
		} catch (reason) {
			setError(String(reason));
		} finally {
			setPending(false);
		}
	}
	return (
		<section className="health-check" aria-label="Sandbox health">
			<div>
				<h2>Sandbox health</h2>
				<p>
					Check storage, the workspace, network access and model connections.
				</p>
			</div>
			<button type="button" disabled={pending} onClick={diagnose}>
				{pending ? "Checking…" : result ? "Check again" : "Diagnose"}
			</button>
			<div role="status">
				{pending && "Checking sandbox connections…"}
				{result && (
					<>
						<strong>
							{result.issues.length ? "Needs attention" : "All checks passed"}
						</strong>
						{result.issues.length > 0 && (
							<ul>
								{result.issues.map((item) => (
									<li key={item}>{item}</li>
								))}
							</ul>
						)}
						<details>
							<summary>Passed checks ({result.checks.length})</summary>
							<ul>
								{result.checks.map((item) => (
									<li key={item}>{item}</li>
								))}
							</ul>
						</details>
					</>
				)}
			</div>
			{result && result.repair.length > 0 && (
				<button type="button" className="primary" onClick={onRepair}>
					Repair connections
				</button>
			)}
			{error && (
				<div role="alert" ref={errorRef} tabIndex={-1} className="error">
					{error}
					<button type="button" onClick={() => setError("")}>
						Dismiss
					</button>
				</div>
			)}
		</section>
	);
}

function containerStatus(status: string) {
	const label =
		status === "exited"
			? "Stopped"
			: status === "running"
				? "Running"
				: status === "paused"
					? "Paused"
					: status || "Unknown";
	const Icon =
		status === "running"
			? CirclePlay
			: status === "exited" || status === "paused"
				? CirclePause
				: CircleHelp;
	return {
		label,
		display: (
			<span className="container-status" data-status={status}>
				<Icon size={16} aria-hidden="true" />
				{label}
			</span>
		),
	};
}

export function DiagnosticsView({
	name,
	initialArea = "Containers",
	onBack,
	onRequest,
	onLifecycle,
	onOpenBrowser,
	opening,
}: {
	name: string;
	initialArea?: Area;
	onBack: () => void;
	onRequest: (id: string) => void;
	onLifecycle: (action: LifecycleAction, instance: string) => void;
	onOpenBrowser: (instance: string) => void;
	opening?: Opening;
}) {
	const base = `/api/sandboxes/${encodeURIComponent(name)}`;
	const [data, setData] = useState<Diagnostics | null>(null);
	const [area, setArea] = useState<Area>(initialArea);
	const [revision, setRevision] = useState(0);
	const [loading, setLoading] = useState(true);
	const [error, setError] = useState("");
	const [container, setContainer] = useState("");
	const [tail, setTail] = useState("100");
	const [logs, setLogs] = useState<LogResult | null>(null);
	const [logError, setLogError] = useState("");
	const [reading, setReading] = useState(false);
	const stale = loading || Boolean(error || data?.inspection_error);
	const logRequest = useRef(0);
	const logAbort = useRef<AbortController | null>(null);
	// biome-ignore lint/correctness/useExhaustiveDependencies: revision is the user's explicit refresh trigger.
	useEffect(() => {
		let current = true;
		logRequest.current += 1;
		logAbort.current?.abort();
		setLoading(true);
		setError("");
		setReading(false);
		setLogError("");
		void api<Diagnostics>(`${base}/diagnostics`)
			.then((value) => {
				if (!current) return;
				setData((previous) =>
					previous?.instance === value.instance && value.containers === null
						? { ...value, containers: previous.containers }
						: value,
				);
				setLogs((previous) =>
					previous &&
					previous.instance === value.instance &&
					(value.containers === null ||
						value.containers.some((row) => row.name === previous.container))
						? previous
						: null,
				);
				setContainer((selected) =>
					value.containers === null ||
					value.containers.some((row) => row.name === selected)
						? selected
						: value.containers?.[0]?.name || "",
				);
			})
			.catch((reason) => {
				if (current) setError(String(reason));
			})
			.finally(() => {
				if (current) setLoading(false);
			});
		return () => {
			current = false;
			logRequest.current += 1;
			logAbort.current?.abort();
		};
	}, [base, revision]);

	function invalidateLogs() {
		logRequest.current += 1;
		logAbort.current?.abort();
		setReading(false);
		setLogError("");
		setLogs(null);
	}
	async function readLogs() {
		if (!data || stale) return;
		const lines = Number(tail);
		if (!Number.isSafeInteger(lines) || lines <= 0) {
			setLogError("Enter a positive whole number of log lines.");
			return;
		}
		const owner = ++logRequest.current;
		logAbort.current?.abort();
		const controller = new AbortController();
		logAbort.current = controller;
		setReading(true);
		setLogError("");
		setLogs(null);
		try {
			const value = await api<LogResult>(
				`${base}/logs`,
				{
					instance: data.instance,
					container,
					tail: lines,
				},
				controller.signal,
			);
			if (owner === logRequest.current) setLogs(value);
		} catch (reason) {
			if (owner === logRequest.current) setLogError(String(reason));
		} finally {
			if (owner === logRequest.current) setReading(false);
		}
	}
	return (
		<section className="diagnostics-view">
			<button type="button" className="breadcrumb" onClick={onBack}>
				<ArrowLeft size={18} /> Sandboxes
			</button>
			<div className="page-heading">
				<div>
					<h1>Troubleshooting</h1>
					<p>{name}</p>
				</div>
				<button
					type="button"
					disabled={loading}
					onClick={() => setRevision((value) => value + 1)}
				>
					<RefreshCw size={18} /> Refresh details
				</button>
			</div>
			{error ? (
				<div className="error" role="alert">
					{error}
				</div>
			) : null}
			{loading ? (
				<p role="status">
					<LoaderCircle className="spin" size={18} /> Reading sandbox details…
				</p>
			) : null}
			{data ? (
				<div className="diagnostic-snapshot" aria-busy={loading}>
					{error || data.inspection_error ? (
						<p role="status">
							Showing previously loaded details. Refresh successfully before
							using their actions.
						</p>
					) : null}
					<Tabs
						label="Troubleshooting areas"
						items={areas.map((id) => ({ id, label: id }))}
						selected={area}
						onSelect={(id) => {
							invalidateLogs();
							setArea(id as typeof area);
						}}
					>
						<div className="diagnostic-panel">
							{area === "Containers" ? (
								<>
									{!stale && (
										<HealthCheck
											base={base}
											instance={data.instance}
											onRepair={() => onLifecycle("repair", data.instance)}
										/>
									)}
									<h2>Containers</h2>
									{data.inspection_error ? (
										<div className="error" role="alert">
											{data.inspection_error}
										</div>
									) : null}
									{data.containers === null ? (
										<p>
											Factory could not query the container engine. Check{" "}
											{data.engine}, then choose Refresh details.
										</p>
									) : !data.containers.length ? (
										<p>There are no containers for this sandbox.</p>
									) : (
										<CollectionTable
											label="Sandbox containers"
											columnLabels={{
												name: "Role",
												description: "Container",
												version: "Status",
											}}
											searchHint="Role, name, purpose or status…"
											keepVersionOnNarrow
											rows={data.containers.map((row) => ({
												id: row.name,
												name: row.role,
												description: row.name,
												version: containerStatus(row.status).label,
												versionDisplay: containerStatus(row.status).display,
												details: [
													["Container", row.name],
													["Purpose", row.purpose],
													["Engine status", row.status],
												],
												actions: (
													<button
														type="button"
														disabled={stale}
														onClick={() => {
															invalidateLogs();
															setContainer(row.name);
															setArea("Logs");
														}}
													>
														Read logs
													</button>
												),
											}))}
										/>
									)}
								</>
							) : area === "Logs" ? (
								<>
									<h2>Container logs</h2>
									<div className="diagnostic-log-controls">
										<div className="field">
											<label htmlFor="diagnostic-container">Container</label>
											<select
												id="diagnostic-container"
												value={container}
												onChange={(event) => {
													invalidateLogs();
													setContainer(event.target.value);
												}}
											>
												{(data.containers || []).map((row) => (
													<option key={row.name} value={row.name}>
														{row.role} · {row.name}
													</option>
												))}
											</select>
										</div>
										<div className="field">
											<label htmlFor="diagnostic-log-lines">
												Recent log lines
											</label>
											<input
												id="diagnostic-log-lines"
												type="number"
												min="1"
												step="1"
												value={tail}
												onChange={(event) => {
													invalidateLogs();
													setTail(event.target.value);
												}}
											/>
										</div>
										<button
											type="button"
											disabled={!container || reading || stale}
											onClick={() => void readLogs()}
										>
											{reading ? (
												<>
													<LoaderCircle className="spin" size={18} /> Reading
													logs…
												</>
											) : (
												"Read logs"
											)}
										</button>
									</div>
									{!container ? (
										<p>
											No container is available. Check Containers and refresh
											its details.
										</p>
									) : null}
									{logError ? (
										<div className="error" role="alert">
											{logError}
										</div>
									) : null}
									{logs ? (
										<section
											className="diagnostic-log-result"
											aria-label="Container log output"
										>
											{logs.exit_status !== 0 ? (
												<div className="error" role="alert">
													Reading logs failed with exit status{" "}
													{logs.exit_status}. Check the diagnostic below, then
													retry.
												</div>
											) : null}
											<p>
												{logs.container} · requested {logs.tail} recent lines
											</p>
											{logs.lookup_output ? (
												<details>
													<summary>
														Container lookup diagnostic
														{logs.lookup_truncated ? " (truncated)" : ""}
													</summary>
													<pre>{logs.lookup_output}</pre>
												</details>
											) : null}
											{logs.truncated ? (
												<p className="notice">
													Showing the last {logs.display_bytes / 1024} KiB. Use
													Factory’s logs command in a terminal for the complete
													output.
													{logs.omitted_partial_line
														? " An incomplete leading line was omitted."
														: ""}
												</p>
											) : null}
											<pre>
												{logs.output ||
													(logs.omitted_partial_line
														? "An oversized partial log line was omitted."
														: "No log output was returned.")}
											</pre>
										</section>
									) : null}
								</>
							) : area === "Maintenance" ? (
								<MaintenanceActions
									key={data.instance}
									name={name}
									instance={data.instance}
									onLifecycle={onLifecycle}
									onOpenBrowser={onOpenBrowser}
									opening={opening}
								/>
							) : area === "Profile" ? (
								<>
									<h2>{data.profile.name || "Container profile"}</h2>
									{data.profile.description ? (
										<p>{data.profile.description}</p>
									) : null}
									{data.profile.information_error ? (
										<div className="error" role="alert">
											{data.profile.information_error}
										</div>
									) : null}
									<dl className="diagnostic-facts">
										{data.profile.information.map(([label, value]) => (
											<div key={label}>
												<dt>{label}</dt>
												<dd>{value || "Not recorded"}</dd>
											</div>
										))}
									</dl>
									<div className="diagnostic-guide">
										<h3>Profile guide</h3>
										{data.profile.guide_error ? (
											<div className="error" role="alert">
												{data.profile.guide_error}
											</div>
										) : (
											<div className="diagnostic-guide-text">
												{data.profile.guide ||
													"This profile does not include a guide."}
											</div>
										)}
									</div>
								</>
							) : (
								<>
									<h2>Alerts</h2>
									{!data.alerts.length ? (
										<p>No alerts were reported for this sandbox.</p>
									) : (
										<ul className="diagnostic-alerts">
											{data.alerts.map((alert) => (
												<li key={`${alert.action}:${alert.title}`}>
													<details>
														<summary>
															{alert.blocking ? (
																<CircleAlert size={18} aria-hidden="true" />
															) : (
																<Info size={18} aria-hidden="true" />
															)}
															<span>{alert.title}</span>
															{alert.blocking ? (
																<span className="diagnostic-blocking">
																	Action required
																</span>
															) : null}
														</summary>
														<p>{alert.description}</p>
														{alert.action === "settings-request" &&
														data.request_id ? (
															<button
																type="button"
																disabled={stale}
																onClick={() => onRequest(data.request_id)}
															>
																View settings request
															</button>
														) : null}
													</details>
												</li>
											))}
										</ul>
									)}
								</>
							)}
						</div>
					</Tabs>
				</div>
			) : null}
		</section>
	);
}
