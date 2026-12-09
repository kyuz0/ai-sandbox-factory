import { clearCopiedManagerSession } from "./api";

export interface EditorTab {
	tab: Window;
	document: Document;
	controller: AbortController;
}
const pending = new Set<EditorTab>();

export function ownsEditorTab(owner: EditorTab): boolean {
	try {
		return (
			!owner.tab.closed &&
			owner.tab.document === owner.document &&
			owner.tab.location.href === "about:blank"
		);
	} catch {
		return false;
	}
}
export function releaseEditorTab(owner: EditorTab): void {
	pending.delete(owner);
}
export function closeEditorTab(owner: EditorTab): void {
	if (ownsEditorTab(owner)) owner.tab.close();
	releaseEditorTab(owner);
}
export function cancelEditorTabs(): void {
	for (const owner of pending) {
		owner.controller.abort();
		closeEditorTab(owner);
	}
}
export function reserveEditorTab(): EditorTab | null {
	const tab = window.open("about:blank", "_blank");
	if (!tab) return null;
	const owner = {
		tab,
		document: tab.document,
		controller: new AbortController(),
	};
	try {
		tab.opener = null;
		clearCopiedManagerSession(tab.sessionStorage);
		pending.add(owner);
		return owner;
	} catch (error) {
		closeEditorTab(owner);
		throw error;
	}
}
