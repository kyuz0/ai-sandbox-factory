import { ChevronDown, ExternalLink } from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";
import { api } from "./api";

interface Update {
	installed: string;
	available: string | null;
	command: string[];
	pipx: boolean;
	links: Record<string, string>;
	guidance: string;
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

function Instructions({ update }: { update: Update }) {
	return (
		<ol className="update-steps">
			<li>
				{update.pipx ? (
					<>
						In a terminal, run <code>{update.command.join(" ")}</code>
					</>
				) : (
					<>
						Update Factory{" "}
						{update.links?.["Upgrade guide"] ? (
							<a
								href={update.links["Upgrade guide"]}
								aria-label="using the upgrade guide (opens in a new tab)"
								target="_blank"
								rel="noreferrer"
							>
								using the upgrade guide
							</a>
						) : (
							"the same way you installed it"
						)}
						.
					</>
				)}
			</li>
			<li>
				Run <code>ai-sandbox-factory web</code> with your usual options and
				confirm the restart.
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
			<div role="status" aria-label="Factory update">
				<strong>Factory {update.available} is available</strong>
				<Instructions update={update} />
			</div>
			{close}
			<ReleaseNotes update={update} inNotice />
		</div>
	);
}

export function ReleaseNotes({
	update,
	inNotice = false,
}: {
	update: Update | null;
	inNotice?: boolean;
}) {
	if (!update?.links) return null;
	return (
		<details className="factory-releases explanation">
			<summary>
				<ChevronDown size={16} aria-hidden="true" />
				{inNotice
					? "Release notes"
					: "Factory " + update.installed + " · Release notes"}
			</summary>
			{!inNotice && update.available ? <Instructions update={update} /> : null}
			<p>{update.guidance}</p>
			<div className="release-links">
				{Object.entries(update.links ?? {}).map(([label, url]) => (
					<a
						key={url}
						href={url}
						target="_blank"
						rel="noreferrer"
						aria-label={`${label} (opens in a new tab)`}
					>
						{label} <ExternalLink size={14} aria-hidden="true" />
					</a>
				))}
			</div>
		</details>
	);
}
