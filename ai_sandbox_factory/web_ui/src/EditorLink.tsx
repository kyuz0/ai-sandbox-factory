import { useEffect, useRef, useState } from "react";
import { api } from "./api";

export function EditorLink({ job }: { job: string }) {
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState("");
	const live = useRef(true);
	useEffect(() => {
		live.current = true;
		return () => {
			live.current = false;
		};
	}, []);
	async function open() {
		if (busy) return;
		const tab = window.open("about:blank", "_blank");
		if (!tab) {
			setError(
				"The browser blocked the editor tab. Allow new tabs for Factory, then choose Open editor again.",
			);
			return;
		}
		setBusy(true);
		setError("");
		try {
			tab.opener = null;
			const result = await api<{ url: string }>(
				`/api/jobs/${encodeURIComponent(job)}/editor-link`,
				{},
			);
			if (tab.closed)
				throw new Error(
					"The editor tab was closed while its link was being prepared. Choose Open editor again when you are ready.",
				);
			tab.location.replace(result.url);
		} catch (reason) {
			tab.close();
			if (live.current)
				setError(reason instanceof Error ? reason.message : String(reason));
		} finally {
			if (live.current) setBusy(false);
		}
	}
	return (
		<div className="editor-link">
			<button
				type="button"
				className="primary"
				onClick={() => void open()}
				disabled={busy}
			>
				{busy ? "Opening editor…" : "Open editor"}
			</button>
			{error ? (
				<p className="error" role="alert">
					{error}
				</p>
			) : null}
		</div>
	);
}
