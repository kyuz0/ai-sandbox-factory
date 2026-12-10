import { useEffect, useState } from "react";
import { api } from "./api";

interface Update {
	installed: string;
	available: string | null;
	command: string[];
	pipx: boolean;
}

export function ApplicationUpdate({ connected }: { connected: boolean }) {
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
	if (!connected || !update?.available) return null;
	return (
		<div
			className="application-update"
			aria-label="Factory update"
			role="status"
		>
			<strong>Factory {update.available} is available</strong>
			<span>
				Installed: {update.installed}.{" "}
				{update.pipx
					? "Run in your terminal:"
					: "For a pipx installation, run:"}
			</span>
			<code>{update.command.join(" ")}</code>
			{!update.pipx ? (
				<span>
					This installation uses another method; update it using that method.
				</span>
			) : null}
		</div>
	);
}
