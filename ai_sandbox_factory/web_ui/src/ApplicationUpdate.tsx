import { Check, ChevronDown, Copy, ExternalLink } from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";
import { api } from "./api";

interface Update {
	installed: string;
	available: string | null;
	command: string[];
	pipx: boolean;
	links: Record<string, string>;
	notes_url: string | null;
}

export function useApplicationUpdate(connected: boolean) {
	const [update, setUpdate] = useState<Update | null>(null);
	useEffect(() => {
		if (!connected) return;
		let active = true;
		const controller = new AbortController();
		const check = async () => {
			try {
				const value = await api<Update>(
					"/api/application-update",
					undefined,
					controller.signal,
				);
				if (active) setUpdate(value);
			} catch {
				/* Keep the last known notice when the connection is unavailable. */
			}
		};
		void check();
		const timer = setInterval(() => void check(), 900000);
		return () => {
			active = false;
			controller.abort();
			clearInterval(timer);
		};
	}, [connected]);
	return connected ? update : null;
}

export function Command({ command }: { command: string }) {
	const [result, setResult] = useState("");
	useEffect(() => {
		if (result !== "Copied") return;
		const timer = setTimeout(() => setResult(""), 2000);
		return () => clearTimeout(timer);
	}, [result]);

	async function copy() {
		try {
			await navigator.clipboard.writeText(command);
			setResult("Copied");
		} catch {
			setResult("Select the command and copy it manually.");
		}
	}

	return (
		<>
			<div className="update-command">
				<code>{command}</code>
				<button
					type="button"
					onClick={copy}
					aria-label={`Copy ${command}`}
					title="Copy command"
				>
					{result === "Copied" ? <Check size={17} /> : <Copy size={17} />}
				</button>
			</div>
			<span
				aria-live="polite"
				className={result === "Copied" ? "sr-only" : undefined}
			>
				{result}
			</span>
		</>
	);
}

function ReleaseLink({ label, url }: { label: string; url: string }) {
	return (
		<a
			href={url}
			target="_blank"
			rel="noreferrer"
			aria-label={`${label} (opens in a new tab)`}
		>
			{label} <ExternalLink size={14} aria-hidden="true" />
		</a>
	);
}

function Instructions({ update }: { update: Update }) {
	return (
		<ol className="update-steps">
			<li>
				{update.pipx ? (
					<>
						Run in a terminal. The manager will close.
						<Command command={update.command.join(" ")} />
					</>
				) : (
					<>
						Follow the{" "}
						<ReleaseLink
							label="upgrade guide"
							url={update.links["Upgrade guide"]}
						/>
						.
					</>
				)}
			</li>
			<li>
				Reopen with your usual options.
				<Command command="ai-sandbox-factory web" />
			</li>
		</ol>
	);
}

export function ApplicationUpdate({
	update,
	close,
}: {
	update: Update;
	close: ReactNode;
}) {
	return (
		<div className="application-update">
			<div>
				<div
					className="update-heading"
					role="status"
					aria-label="Factory update"
				>
					<strong>Factory {update.available} is available</strong>
					{update.notes_url ? (
						<ReleaseLink label="Release notes" url={update.notes_url} />
					) : null}
				</div>
				<Instructions update={update} />
			</div>
			{close}
		</div>
	);
}

export function ReleaseNotes({
	update,
	showSteps,
}: {
	update: Update | null;
	showSteps: boolean;
}) {
	if (!update?.links) return null;
	return (
		<details className="factory-releases explanation">
			<summary>
				<ChevronDown size={16} aria-hidden="true" />
				Factory {update.installed} · Updates and releases
			</summary>
			{showSteps && update.available ? <Instructions update={update} /> : null}
			<div className="release-links">
				{Object.entries(update.links).map(([label, url]) => (
					<ReleaseLink key={url} label={label} url={url} />
				))}
			</div>
		</details>
	);
}
