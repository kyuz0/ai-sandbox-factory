import { useEffect, useId, useRef, useState } from "react";
import { api } from "./api";
import type { LifecycleAction } from "./LifecycleView";
import type { Opening } from "./useSandboxOpen";
import "./MaintenanceActions.css";

interface Runtime {
	name: string;
	instance: string;
	status: string;
	container_id: string;
	editor_running: boolean;
}
interface Maintenance extends Runtime {
	agent: string;
	browser_available: boolean;
	default_client: string;
	rebuild_title: string;
	updates: {
		status: "available" | "current" | "unknown" | "custom";
		reason?: string;
		notice?: string;
		changes: { role: string; label: string; count?: number }[];
		effects?: string[];
	};
}
type TerminalAction = "open-cli" | "saved-cli" | "shell" | "primary-login";
interface Handoff {
	title: string;
	explanation: string;
	command: string;
}

export function TerminalDialog({
	base,
	instance,
	action,
	onClose,
}: {
	base: string;
	instance: string;
	action: TerminalAction;
	onClose: () => void;
}) {
	const dialog = useRef<HTMLDialogElement>(null);
	const id = useId();
	const [data, setData] = useState<Handoff | null>(null);
	const [status, setStatus] = useState("");
	const [error, setError] = useState("");
	const [busy, setBusy] = useState(false);
	const [request, setRequest] = useState(0);
	const live = useRef(false);
	useEffect(() => {
		live.current = true;
		const node = dialog.current;
		const previous = document.activeElement;
		node?.showModal();
		return () => {
			live.current = false;
			node?.close();
			if (previous instanceof HTMLElement && previous.isConnected)
				previous.focus();
		};
	}, []);
	useEffect(() => {
		const owner = new AbortController();
		if (request > 0) setError("");
		void api<Handoff>(
			`${base}/terminal-handoff`,
			{ instance, action },
			owner.signal,
		)
			.then((value) => {
				if (!owner.signal.aborted) setData(value);
			})
			.catch((reason) => {
				if (!owner.signal.aborted) setError(String(reason));
			});
		return () => owner.abort();
	}, [base, instance, action, request]);
	async function checkStatus() {
		setBusy(true);
		setError("");
		setStatus("");
		try {
			const value = await api<Runtime>(`${base}/maintenance-status`, {
				instance,
			});
			if (live.current)
				setStatus(
					`Sandbox is ${value.status}. Browser editor is ${value.editor_running ? "running" : "stopped"}.`,
				);
		} catch (reason) {
			if (live.current) setError(String(reason));
		} finally {
			if (live.current) setBusy(false);
		}
	}
	async function copy() {
		if (!data) return;
		setError("");
		try {
			await navigator.clipboard.writeText(data.command);
			if (live.current) setStatus("Command copied.");
		} catch {
			if (live.current)
				setError(
					"Clipboard access is unavailable. Select and copy the command above.",
				);
		}
	}
	return (
		<dialog
			className="modal terminal-handoff"
			ref={dialog}
			aria-labelledby={id}
			onCancel={(event) => {
				event.preventDefault();
				onClose();
			}}
		>
			<h2 id={id}>{data?.title || "Open a terminal session"}</h2>
			<div className="modal-body">
				{data ? (
					<>
						<p>{data.explanation}</p>
						<pre>{data.command}</pre>
						<div className="maintenance-buttons">
							<button type="button" onClick={() => void copy()}>
								Copy command
							</button>
							<button
								type="button"
								disabled={busy}
								onClick={() => void checkStatus()}
							>
								{busy ? "Checking status…" : "Check sandbox status"}
							</button>
						</div>
					</>
				) : error ? (
					<button type="button" onClick={() => setRequest((n) => n + 1)}>
						Retry command
					</button>
				) : (
					<p role="status">Reading the terminal command…</p>
				)}
				{status ? <p role="status">{status}</p> : null}
				{error ? (
					<p className="error" role="alert">
						{error}
					</p>
				) : null}
			</div>
			<div className="modal-actions">
				<button type="button" onClick={onClose}>
					Close
				</button>
			</div>
		</dialog>
	);
}

function MCPConnections({ base, data }: { base: string; data: Maintenance }) {
	const [result, setResult] = useState<{
		output: string;
		exit_code: number;
	} | null>(null);
	const [error, setError] = useState("");
	const [reading, setReading] = useState(false);
	const owner = useRef<AbortController | null>(null);
	useEffect(() => () => owner.current?.abort(), []);
	function reset() {
		owner.current?.abort();
		setReading(false);
		setError("");
		setResult(null);
	}
	async function read() {
		reset();
		const request = new AbortController();
		owner.current = request;
		setReading(true);
		try {
			const value = await api<{ output: string; exit_code: number }>(
				`${base}/mcp-list`,
				{ instance: data.instance, container_id: data.container_id },
				request.signal,
			);
			if (!request.signal.aborted) setResult(value);
		} catch (reason) {
			if (!request.signal.aborted) setError(String(reason));
		} finally {
			if (!request.signal.aborted) setReading(false);
		}
	}
	return (
		<details
			className="maintenance-mcp"
			onToggle={(event) => {
				if (!event.currentTarget.open) reset();
			}}
		>
			<summary>Pi MCP connections</summary>
			{data.status !== "running" ? (
				<p>Start the sandbox to check its configured MCP connections.</p>
			) : (
				<>
					<p>
						Check which configured servers can connect and how many tools each
						provides.
					</p>
					<button type="button" onClick={() => void read()} disabled={reading}>
						{reading ? "Checking connections…" : "Check connections"}
					</button>
				</>
			)}
			{error ? (
				<p role="alert" className="error">
					{error}
				</p>
			) : null}
			{result ? (
				<pre role={result.exit_code ? "alert" : "status"}>{result.output}</pre>
			) : null}
		</details>
	);
}

export function MaintenanceActions({
	name,
	instance,
	onLifecycle,
	onOpenBrowser,
	opening,
}: {
	name: string;
	instance: string;
	onLifecycle: (action: LifecycleAction, instance: string) => void;
	onOpenBrowser: (instance: string) => void;
	opening?: Opening;
}) {
	const base = `/api/sandboxes/${encodeURIComponent(name)}`;
	const [data, setData] = useState<Maintenance | null>(null);
	const [error, setError] = useState("");
	const [revision, setRevision] = useState(0);
	const [terminal, setTerminal] = useState<TerminalAction | null>(null);
	const openedHere = opening?.ready && opening.target?.instance === instance;
	const previouslyOpen = useRef(openedHere);
	useEffect(() => {
		const justOpened = openedHere && !previouslyOpen.current;
		previouslyOpen.current = openedHere;
		if (!justOpened) return;
		const request = new AbortController();
		void api<Runtime>(
			`${base}/maintenance-status`,
			{ instance },
			request.signal,
		)
			.then((value) => {
				if (!request.signal.aborted)
					setData((current) => current && { ...current, ...value });
			})
			.catch((reason) => {
				if (!request.signal.aborted) setError(String(reason));
			});
		return () => request.abort();
	}, [base, instance, openedHere]);
	useEffect(() => {
		const request = new AbortController();
		setData(null);
		if (revision > 0) setError("");
		setTerminal(null);
		void api<Maintenance>(`${base}/maintenance`, { instance }, request.signal)
			.then((value) => {
				if (!request.signal.aborted) setData(value);
			})
			.catch((reason) => {
				if (!request.signal.aborted) setError(String(reason));
			});
		return () => request.abort();
	}, [base, instance, revision]);
	if (error)
		return (
			<>
				<p className="error" role="alert">
					{error}
				</p>
				<button type="button" onClick={() => setRevision((v) => v + 1)}>
					Retry maintenance
				</button>
			</>
		);
	if (!data)
		return <p role="status">Reading container versions and editor status…</p>;
	const updates = data.updates;
	return (
		<div className="maintenance-actions">
			<section>
				<h2>Containers and software</h2>
				{updates.notice ? <p>{updates.notice}</p> : null}
				{updates.status === "available" ? (
					<>
						<p>
							Updates available for{" "}
							{updates.changes
								.map(
									(change) =>
										change.label +
										((change.count ?? 1) > 1 ? " × " + change.count : ""),
								)
								.join(", ")}
							.
						</p>
						{updates.reason ? <p>{updates.reason}</p> : null}
					</>
				) : (
					<p>
						{updates.reason ||
							(updates.status === "current"
								? "Containers are up to date."
								: "Factory cannot compare the applied container versions.")}
					</p>
				)}
				<div className="maintenance-buttons">
					{updates.status === "available" ? (
						<button
							type="button"
							onClick={() => onLifecycle("container-updates", instance)}
						>
							Review container updates
						</button>
					) : null}
					<button
						type="button"
						onClick={() => onLifecycle("rebuild", instance)}
					>
						{data.rebuild_title}
					</button>
				</div>
			</section>
			<section>
				<h2>Clients and shell</h2>
				<p>
					Saved client ·{" "}
					{data.default_client === "browser" ? "Browser editor" : "Agent CLI"}
				</p>
				<div className="maintenance-buttons">
					{data.browser_available ? (
						<button
							type="button"
							onClick={() => onOpenBrowser(instance)}
							disabled={opening?.busy}
						>
							{opening?.busy
								? "Opening browser editor…"
								: "Open with browser editor"}
						</button>
					) : null}
					<button type="button" onClick={() => setTerminal("open-cli")}>
						Open agent CLI
					</button>
					<button type="button" onClick={() => setTerminal("shell")}>
						Container shell
					</button>
					{data.editor_running ? (
						<button
							type="button"
							onClick={() => onLifecycle("stop-editor", instance)}
						>
							Stop browser editor
						</button>
					) : null}
				</div>
			</section>
			{data.agent === "pi" ? <MCPConnections base={base} data={data} /> : null}
			{terminal ? (
				<TerminalDialog
					action={terminal}
					instance={instance}
					base={base}
					onClose={() => setTerminal(null)}
				/>
			) : null}
		</div>
	);
}
