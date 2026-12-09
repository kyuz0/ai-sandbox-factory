import { ArrowLeft, LoaderCircle, RefreshCw } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api } from "./api";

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
const areas = ["Containers", "Logs", "Profile", "Alerts"] as const;
type Area = (typeof areas)[number];

export function DiagnosticsView({
	name,
	onBack,
	onRequest,
}: {
	name: string;
	onBack: () => void;
	onRequest: (id: string) => void;
}) {
	const base = `/api/sandboxes/${encodeURIComponent(name)}`;
	const [data, setData] = useState<Diagnostics | null>(null);
	const [area, setArea] = useState<Area>("Containers");
	const [revision, setRevision] = useState(0);
	const [loading, setLoading] = useState(true);
	const [error, setError] = useState("");
	const [container, setContainer] = useState("");
	const [tail, setTail] = useState("100");
	const [logs, setLogs] = useState<LogResult | null>(null);
	const [logError, setLogError] = useState("");
	const [reading, setReading] = useState(false);
	const logRequest = useRef(0);
	const logAbort = useRef<AbortController | null>(null);
	useEffect(() => {
		let current = true;
		if (revision > 0) setData(null);
		logRequest.current += 1;
		logAbort.current?.abort();
		setLoading(true);
		setError("");
		setReading(false);
		setLogs(null);
		setLogError("");
		void api<Diagnostics>(`${base}/diagnostics`)
			.then((value) => {
				if (!current) return;
				setData(value);
				setContainer((selected) =>
					value.containers?.some((row) => row.name === selected)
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
		if (!data) return;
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
			{data && !loading && !error ? (
				<>
					<div
						className="diagnostic-tabs"
						role="tablist"
						aria-label="Troubleshooting areas"
					>
						{areas.map((item) => (
							<button
								key={item}
								type="button"
								role="tab"
								id={`diagnostic-${item}`}
								aria-controls="diagnostic-panel"
								aria-selected={item === area}
								onClick={() => {
									if (item === area) return;
									invalidateLogs();
									setArea(item);
								}}
								tabIndex={item === area ? 0 : -1}
								onKeyDown={(event) => {
									const index = areas.indexOf(area);
									const next =
										event.key === "ArrowRight"
											? areas[(index + 1) % areas.length]
											: event.key === "ArrowLeft"
												? areas[(index + areas.length - 1) % areas.length]
												: event.key === "Home"
													? areas[0]
													: event.key === "End"
														? areas[areas.length - 1]
														: null;
									if (!next) return;
									event.preventDefault();
									invalidateLogs();
									setArea(next);
									event.currentTarget.parentElement
										?.querySelector<HTMLButtonElement>(`#diagnostic-${next}`)
										?.focus();
								}}
							>
								{item}
							</button>
						))}
					</div>
					<section
						className="form-section diagnostic-panel"
						id="diagnostic-panel"
						role="tabpanel"
						aria-labelledby={`diagnostic-${area}`}
					>
						{area === "Containers" ? (
							<>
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
									<div className="diagnostic-cards">
										{data.containers.map((row) => (
											<article key={row.name} className="diagnostic-card">
												<div className="diagnostic-card-heading">
													<h3>{row.role}</h3>
													<span>
														{row.status === "exited" ? "Stopped" : row.status}
													</span>
												</div>
												<p className="diagnostic-name">{row.name}</p>
												<p>{row.purpose}</p>
												<button
													type="button"
													onClick={() => {
														invalidateLogs();
														setContainer(row.name);
														setArea("Logs");
													}}
												>
													Read logs
												</button>
											</article>
										))}
									</div>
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
										disabled={!container || reading}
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
										No container is available. Check Containers and refresh its
										details.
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
												Reading logs failed with exit status {logs.exit_status}.
												Check the diagnostic below, then retry.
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
									<div className="diagnostic-cards">
										{data.alerts.map((alert) => (
											<article key={alert.action} className="diagnostic-card">
												<h3>{alert.title}</h3>
												<p>{alert.description}</p>
												{alert.action === "settings-request" &&
												data.request_id ? (
													<button
														type="button"
														onClick={() => onRequest(data.request_id)}
													>
														View settings request
													</button>
												) : null}
											</article>
										))}
									</div>
								)}
							</>
						)}
					</section>
				</>
			) : null}
		</section>
	);
}
