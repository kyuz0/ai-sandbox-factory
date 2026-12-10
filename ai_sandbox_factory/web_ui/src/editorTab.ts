import { clearCopiedManagerSession } from "./api";
import openingStyles from "./editorOpening.css?inline";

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
function showOpening(document: Document, name?: string) {
	document.title = "Opening sandbox editor";
	document.documentElement.lang = "en";
	// A reserved about:blank document does not fetch linked stylesheets.
	// Construct the bundled static sheet in the document that adopts it.
	const popup = document.defaultView;
	if (!popup) throw new Error("The editor tab closed before it could open.");
	const sheet = new popup.CSSStyleSheet();
	sheet.replaceSync(openingStyles);
	document.adoptedStyleSheets = [sheet];
	document.body.className = "brand-surface editor-opening-page";
	const main = document.createElement("main");
	const title = document.createElement("h1");
	title.textContent = "Opening editor";
	const progress = document.createElement("div");
	progress.className = "editor-opening-progress";
	progress.setAttribute("role", "status");
	progress.setAttribute("aria-live", "polite");
	progress.setAttribute("aria-busy", "true");
	const spinner = document.createElementNS("http://www.w3.org/2000/svg", "svg");
	spinner.setAttribute("viewBox", "0 0 24 24");
	spinner.setAttribute("width", "24");
	spinner.setAttribute("height", "24");
	spinner.setAttribute("aria-hidden", "true");
	const circle = document.createElementNS(
		"http://www.w3.org/2000/svg",
		"circle",
	);
	for (const [key, value] of Object.entries({
		cx: "12",
		cy: "12",
		r: "9",
		fill: "none",
		stroke: "currentColor",
		"stroke-width": "2.5",
		"stroke-dasharray": "42 18",
		"stroke-linecap": "round",
	}))
		circle.setAttribute(key, value);
	spinner.append(circle);
	const message = document.createElement("span");
	message.textContent = name
		? `Preparing the editor for ${name}…`
		: "Preparing your editor…";
	progress.append(spinner, message);
	main.append(title, progress);
	document.body.replaceChildren(main);
}

export function reserveEditorTab(name?: string): EditorTab | null {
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
		showOpening(owner.document, name);
		pending.add(owner);
		return owner;
	} catch (error) {
		closeEditorTab(owner);
		throw error;
	}
}
