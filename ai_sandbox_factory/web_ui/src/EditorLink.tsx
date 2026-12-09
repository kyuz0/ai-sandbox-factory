import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import {
	closeEditorTab,
	ownsEditorTab,
	releaseEditorTab,
	reserveEditorTab,
} from "./editorTab";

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
		let owner: ReturnType<typeof reserveEditorTab>;
		try {
			owner = reserveEditorTab();
		} catch (reason) {
			setError(String(reason));
			return;
		}
		if (!owner) {
			setError(
				"The browser blocked the editor tab. Allow new tabs for Factory, then choose Open editor again.",
			);
			return;
		}
		setBusy(true);
		setError("");
		try {
			const result = await api<{ url: string }>(
				`/api/jobs/${encodeURIComponent(job)}/editor-link`,
				{},
				owner.controller.signal,
			);
			if (owner.controller.signal.aborted || !ownsEditorTab(owner))
				throw new Error(
					"The editor tab was closed while its link was being prepared. Choose Open editor again when you are ready.",
				);
			owner.tab.location.replace(result.url);
		} catch (reason) {
			closeEditorTab(owner);
			if (live.current)
				setError(reason instanceof Error ? reason.message : String(reason));
		} finally {
			releaseEditorTab(owner);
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
