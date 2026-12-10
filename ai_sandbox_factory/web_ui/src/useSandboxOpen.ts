import { useCallback, useEffect, useRef, useState } from "react";
import {
	APIError,
	api,
	type BrowserOpenTarget,
	clearOpenSubmission,
	newID,
	type OpenSubmission,
	readOpenSubmission,
	saveOpenSubmission,
} from "./api";
import {
	cancelEditorTabs,
	closeEditorTab,
	type EditorTab,
	ownsEditorTab,
	releaseEditorTab,
	reserveEditorTab,
} from "./editorTab";
import type { Job, Sandbox } from "./types";

export interface Opening {
	message: string;
	busy: boolean;
	target?: BrowserOpenTarget;
	instance?: string;
	error?: string;
	freshAllowed?: boolean;
	ready?: boolean;
}
function wait(signal: AbortSignal): Promise<void> {
	return new Promise((resolve, reject) => {
		const cancel = () => {
			clearTimeout(timer);
			reject(new Error("Opening was interrupted. Its job remains in Jobs."));
		};
		const timer = setTimeout(() => {
			signal.removeEventListener("abort", cancel);
			resolve();
		}, 1000);
		signal.addEventListener("abort", cancel, { once: true });
		if (signal.aborted) cancel();
	});
}

/** Keep launch ownership at App level while the user moves between views. */
export function useSandboxOpen() {
	const [openings, setOpenings] = useState<Record<string, Opening>>({});
	const [handoff, setHandoff] = useState<{
		name: string;
		instance: string;
	} | null>(null);
	const attempts = useRef(new Map<string, EditorTab>());
	const live = useRef(true);
	const terminal = useRef(new Map<string, OpenSubmission>());
	const stop = useCallback(() => {
		cancelEditorTabs();
		attempts.current.clear();
		if (live.current)
			setOpenings((current) =>
				Object.fromEntries(
					Object.entries(current).map(([name, value]) => [
						name,
						{ ...value, busy: false },
					]),
				),
			);
	}, []);
	useEffect(() => {
		live.current = true;
		window.addEventListener("pagehide", stop);
		return () => {
			live.current = false;
			window.removeEventListener("pagehide", stop);
			stop();
		};
	}, [stop]);
	function report(name: string, value: Opening) {
		if (live.current) setOpenings((current) => ({ ...current, [name]: value }));
	}
	async function run(
		name: string,
		attempt: EditorTab,
		target?: BrowserOpenTarget,
		instance?: string,
	) {
		const update = (value: Opening) => {
			if (attempts.current.get(name) === attempt)
				report(name, { ...value, target, instance });
		};
		let submission: OpenSubmission | null = null;
		let admitting = false;
		let delivered = false;
		const signal = attempt.controller.signal;
		try {
			submission = readOpenSubmission(name, target);
			if (submission && instance && submission.body.instance !== instance)
				throw new Error(
					"The previous Open receipt belongs to an earlier sandbox instance. Check its job or retry that exact receipt before a fresh Open.",
				);
			if (!submission) {
				const review = await api<{
					id: string;
					instance: string;
					confirmation: string;
					action: string;
				}>(
					`/api/sandboxes/${encodeURIComponent(name)}/lifecycle-review`,
					target || { action: "open", ...(instance ? { instance } : {}) },
					signal,
				);
				if (signal.aborted || !ownsEditorTab(attempt))
					throw new Error(
						"The editor tab was closed or changed. No Open operation was submitted.",
					);
				if (
					review.action !== (target?.action || "open") ||
					(target && review.instance !== target.instance) ||
					(instance && review.instance !== instance) ||
					review.confirmation !== "" ||
					!/^[a-f0-9]{32}$/.test(review.id) ||
					!/^[a-f0-9]{32}$/.test(review.instance)
				)
					throw new Error(
						"Factory returned an invalid Open review. No operation was submitted.",
					);
				submission = {
					name,
					target,
					body: {
						review: review.id,
						instance: review.instance,
						invocation: newID(),
						confirmation: "",
					},
				};
				saveOpenSubmission(submission);
			}
			admitting = true;
			let job = await api<Job>(
				`/api/sandboxes/${encodeURIComponent(name)}/lifecycle-apply`,
				submission.body,
				signal,
			);
			if (signal.aborted || attempts.current.get(name) !== attempt) return;
			if (
				job.id !== submission.body.review ||
				job.invocation !== submission.body.invocation ||
				job.name !== name ||
				job.kind !== "lifecycle"
			)
				throw new Error(
					"Factory did not confirm this exact Open operation. Check Jobs before retrying.",
				);
			admitting = false;
			while (["admitted", "running"].includes(job.status)) {
				update({
					busy: true,
					message:
						job.steps?.find((step) => step.status === "running")?.label ||
						"Opening editor…",
				});
				if (!ownsEditorTab(attempt))
					throw new Error(
						"The editor tab was closed or changed. The accepted job remains in Jobs.",
					);
				await wait(signal);
				job = await api<Job>(`/api/jobs/${job.id}`, undefined, signal);
				if (signal.aborted || attempts.current.get(name) !== attempt) return;
				if (
					job.id !== submission.body.review ||
					job.invocation !== submission.body.invocation ||
					job.name !== name
				)
					throw new Error(
						"Factory returned another job’s status. Check Jobs; this Open receipt is kept.",
					);
			}
			terminal.current.set(name, submission);
			if (job.status !== "succeeded" || !job.editor_ready) {
				throw new Error(
					job.error ||
						"The editor could not be prepared. Check Jobs for its diagnostic.",
				);
			}
			if (!ownsEditorTab(attempt))
				throw new Error(
					"The editor tab was closed or changed. Use Open editor in Jobs when ready.",
				);
			const result = await api<{ url: string }>(
				`/api/jobs/${job.id}/editor-link`,
				{},
				signal,
			);
			if (signal.aborted || !ownsEditorTab(attempt))
				throw new Error(
					"The editor tab was closed or changed while its link was prepared. Use Open editor in Jobs when ready.",
				);
			attempt.tab.location.replace(result.url);
			delivered = true;
			terminal.current.delete(name);
			clearOpenSubmission(submission);
			update({
				busy: false,
				message: "Editor opened in a new tab.",
				ready: true,
			});
		} catch (reason) {
			let message = reason instanceof Error ? reason.message : String(reason);
			if (
				submission &&
				admitting &&
				reason instanceof APIError &&
				reason.admission === "not-admitted"
			)
				try {
					clearOpenSubmission(submission);
				} catch (error) {
					message += ` The saved retry receipt was kept: ${String(error)}`;
				}
			closeEditorTab(attempt);
			update({
				busy: false,
				message: delivered
					? "Editor opened in a new tab."
					: "Could not open the editor.",
				error: message,
				freshAllowed:
					terminal.current.get(name)?.body.invocation ===
						submission?.body.invocation && Boolean(submission),
			});
		} finally {
			releaseEditorTab(attempt);
			if (attempts.current.get(name) === attempt) attempts.current.delete(name);
		}
	}
	function open(
		name: string,
		fresh = false,
		target?: BrowserOpenTarget,
		instance?: string,
		reserved?: EditorTab,
	) {
		if (attempts.current.has(name)) {
			if (reserved) closeEditorTab(reserved);
			return;
		}
		let attempt: EditorTab | null = null;
		try {
			attempt = reserved ?? reserveEditorTab(name);
			if (
				attempt &&
				(attempt.controller.signal.aborted || !ownsEditorTab(attempt))
			)
				throw new Error("The reserved editor tab changed. Choose Open again.");
			if (!attempt) {
				report(name, {
					target,
					instance,
					busy: false,
					message: "The browser blocked the editor tab.",
					error:
						"Allow popups for Factory, then choose Open again. No Open operation was submitted.",
				});
				return;
			}
			if (fresh) {
				const previous = terminal.current.get(name);
				if (
					!previous ||
					previous.target?.action !== target?.action ||
					previous.target?.instance !== target?.instance
				)
					throw new Error(
						"Check the previous operation in Jobs before starting a new Open.",
					);
				clearOpenSubmission(previous);
				terminal.current.delete(name);
			}
		} catch (error) {
			if (attempt) closeEditorTab(attempt);
			report(name, {
				target,
				instance,
				busy: false,
				message: "Could not open an editor tab.",
				error: String(error),
			});
			return;
		}
		attempts.current.set(name, attempt);
		report(name, { busy: true, message: "Opening editor…", target, instance });
		void run(name, attempt, target, instance);
	}
	function openDefault(row: Sandbox) {
		if (attempts.current.has(row.name)) return;
		if (row.default_client === "pi" && row.instance) {
			setHandoff({ name: row.name, instance: row.instance });
		} else if (row.client_error) {
			report(row.name, {
				busy: false,
				message: "Could not read the saved client.",
				error: row.client_error,
			});
		} else {
			open(row.name, false, undefined, row.instance);
		}
	}
	return {
		openings,
		open,
		openDefault,
		handoff,
		dismissHandoff: () => setHandoff(null),
	};
}
