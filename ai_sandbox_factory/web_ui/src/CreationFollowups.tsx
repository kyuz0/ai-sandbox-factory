import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import {
	closeEditorTab,
	type EditorTab,
	ownsEditorTab,
	reserveEditorTab,
} from "./editorTab";
import type { CreationFollowup, Job } from "./types";

export type CreationSetupTarget = {
	kind: "ssh-generate" | "models" | "open";
	name: string;
	instance: string;
	editorTab?: EditorTab;
};

const labels: Record<CreationFollowup, string> = {
	"ssh-generate": "Set up SSH key",
	"ssh-import": "Import and unlock SSH key",
	models: "Choose model",
	"primary-login": "Sign in",
	open: "Open client",
};

export function CreationFollowups({
	job,
	onSetup,
	stale,
}: {
	job: Job;
	onSetup: (target: CreationSetupTarget) => void;
	stale: boolean;
}) {
	const [busy, setBusy] = useState(false);
	const [message, setMessage] = useState("");
	const [command, setCommand] = useState("");
	const ownership = useRef(0);
	const pendingTab = useRef<EditorTab | null>(null);
	const [checkedBrowser, setCheckedBrowser] = useState(false);
	const current = useRef(job);
	current.current = job;
	useEffect(() => {
		if (stale) {
			setBusy(false);
			setCheckedBrowser(false);
		}
		return () => {
			++ownership.current;
			if (pendingTab.current) {
				pendingTab.current.controller.abort();
				closeEditorTab(pendingTab.current);
				pendingTab.current = null;
			}
		};
	}, [stale]);
	async function choose(action: CreationFollowup) {
		const mine = ++ownership.current;
		setBusy(true);
		setMessage("");
		setCommand("");
		try {
			if (
				action === "open" &&
				(job.creation_client === "browser" || checkedBrowser)
			) {
				pendingTab.current = reserveEditorTab(job.name);
				if (!pendingTab.current)
					throw new Error(
						"The browser blocked the editor tab. Allow new tabs for Factory, then choose Open client again.",
					);
			}
			const data = await api<{
				name: string;
				instance: string;
				action: CreationFollowup;
				client?: string;
				command?: string;
			}>(
				"/api/creation/follow-up",
				{ job: job.id, action },
				pendingTab.current?.controller.signal,
			);
			if (
				mine !== ownership.current ||
				current.current.status !== "succeeded" ||
				!current.current.creation_followups?.includes(action)
			)
				return;
			if (
				data.action !== action ||
				data.name !== job.name ||
				data.instance !== job.creation_instance
			)
				throw new Error(
					"The setup response belongs to a different creation job. Refresh Jobs before continuing.",
				);
			if (data.command) setCommand(data.command);
			else if (action === "open" && data.client === "browser") {
				const editorTab = pendingTab.current;
				if (!editorTab) {
					setCheckedBrowser(true);
					setMessage(
						"The saved client is the browser editor. Choose Open client to open its tab.",
					);
				} else {
					if (editorTab.controller.signal.aborted || !ownsEditorTab(editorTab))
						throw new Error(
							"The editor tab was closed or changed. Choose Open client again.",
						);
					pendingTab.current = null;
					onSetup({
						kind: action,
						name: data.name,
						instance: data.instance,
						editorTab,
					});
				}
			} else if (action === "models" || action === "ssh-generate")
				onSetup({ kind: action, name: data.name, instance: data.instance });
			else
				throw new Error(
					"Factory did not return the requested setup action. Reopen its current settings.",
				);
		} catch (error) {
			if (mine === ownership.current) setMessage(String(error));
		} finally {
			if (mine === ownership.current) {
				if (pendingTab.current) closeEditorTab(pendingTab.current);
				pendingTab.current = null;
				setBusy(false);
			}
		}
	}
	return (
		<section aria-label="Finish sandbox setup">
			<h3>Finish sandbox setup</h3>
			<div className="row-actions">
				{job.creation_followups?.map((action) => (
					<button
						key={action}
						type="button"
						disabled={busy || stale}
						onClick={() => void choose(action)}
					>
						{labels[action]}
					</button>
				))}
			</div>
			{command && (
				<>
					<p>Run this command in a terminal on the computer running Factory.</p>
					<pre className="terminal-command">{command}</pre>
				</>
			)}
			{message && (
				<p role="alert" className="error">
					{message}
				</p>
			)}
		</section>
	);
}
