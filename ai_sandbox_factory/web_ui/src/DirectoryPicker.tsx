import { ArrowUp, File, Folder } from "lucide-react";
import { useEffect, useEffectEvent, useId, useRef, useState } from "react";
import { api } from "./api";

interface Listing {
	path: string;
	value: string;
	parent: string | null;
	entries: {
		name: string;
		path: string;
		outside?: boolean;
		kind?: string;
		reason?: string;
	}[];
	page: number;
	next_page: number | null;
	total: number;
	warnings?: string[];
	file?: string | null;
}

export function DirectoryPicker({
	initial,
	within,
	mode = "directory",
	preserveFileSelection = false,
	onSelect,
	onCancel,
}: {
	initial: string;
	within?: string;
	mode?: "directory" | "file";
	preserveFileSelection?: boolean;
	onSelect: (value: string) => void;
	onCancel: () => void;
}) {
	const id = useId();
	const dialog = useRef<HTMLDialogElement>(null);
	const list = useRef<HTMLDivElement>(null);
	const owner = useRef(0);
	const mounted = useRef(false);
	const [path, setPath] = useState(initial);
	const [hidden, setHidden] = useState(false);
	const [listing, setListing] = useState<Listing | null>(null);
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState("");

	async function load(target: string, showHidden: boolean, page = 0) {
		const request = ++owner.current;
		if (list.current) list.current.scrollTop = 0;
		setPath(target);
		setBusy(true);
		setError("");
		setListing(null);
		try {
			const result = await api<Listing>("/api/folders/list", {
				path: target,
				within: within || "",
				show_hidden: showHidden,
				page,
				...(mode === "file" ? { mode } : {}),
			});
			if (!mounted.current || request !== owner.current) return;
			// A chat archive's format belongs to the selected filename, including a host alias.
			setListing(
				preserveFileSelection && result.file
					? { ...result, file: target }
					: result,
			);
			// The path belongs to the editor. An asynchronous canonical path
			// must not replace a selection between select-all and paste.
		} catch (reason) {
			if (mounted.current && request === owner.current)
				setError(String(reason));
		} finally {
			if (mounted.current && request === owner.current) setBusy(false);
		}
	}

	const initialLoad = useEffectEvent(() => void load(initial, false));
	useEffect(() => {
		mounted.current = true;
		const current = dialog.current;
		const previous = document.activeElement;
		current?.showModal();
		initialLoad();
		return () => {
			mounted.current = false;
			owner.current += 1;
			current?.close();
			if (previous instanceof HTMLElement && previous.isConnected)
				previous.focus();
		};
	}, []);

	return (
		<dialog
			ref={dialog}
			className="modal directory-picker"
			aria-labelledby={`${id}-title`}
			onCancel={(event) => {
				event.preventDefault();
				onCancel();
			}}
		>
			<h2 id={`${id}-title`}>
				{mode === "file" ? "Choose a file" : "Choose a folder"}
			</h2>
			<div className="modal-body directory-content">
				<p className="field-help">
					{mode === "file"
						? "Select a regular file on the computer running Factory. File contents are not shown."
						: "Folders on the computer running Factory."}
					{within ? " Choose the workspace root or a subfolder." : ""}
				</p>
				<form
					className="directory-path"
					onSubmit={(event) => {
						event.preventDefault();
						void load(path, hidden);
					}}
				>
					<label htmlFor={`${id}-path`}>
						{mode === "file" ? "File or folder path" : "Folder path"}
					</label>
					<div className="directory-path-actions">
						<input
							id={`${id}-path`}
							value={path}
							placeholder={listing?.path}
							onChange={(event) => {
								owner.current += 1;
								setPath(event.target.value);
								setListing(null);
								setBusy(false);
								setError("");
							}}
						/>
						<button type="submit">Go</button>
					</div>
				</form>
				<div className="directory-toolbar">
					<button type="button" onClick={() => void load("", hidden)}>
						{within ? "Workspace root" : "Home folder"}
					</button>
					<button
						type="button"
						disabled={!listing?.parent || busy}
						onClick={() => listing?.parent && void load(listing.parent, hidden)}
					>
						<ArrowUp size={16} /> Up
					</button>
					<label className="check-choice">
						<input
							type="checkbox"
							checked={hidden}
							onChange={(event) => {
								setHidden(event.target.checked);
								void load(path, event.target.checked);
							}}
						/>
						{mode === "file"
							? "Show hidden files and folders"
							: "Show hidden folders"}
					</label>
				</div>
				<div ref={list} className="directory-list" aria-busy={busy}>
					{error ? (
						<p className="error" role="alert">
							{error}
						</p>
					) : null}
					{busy ? (
						<p role="status">
							{mode === "file" ? "Reading file names…" : "Reading folders…"}
						</p>
					) : null}
					{listing ? (
						<>
							<ul
								aria-label={mode === "file" ? "Files and folders" : "Folders"}
							>
								{listing.entries.map((entry) => (
									<li key={entry.path}>
										<button
											type="button"
											disabled={entry.outside}
											onClick={() => void load(entry.path, hidden)}
										>
											{entry.kind === "file" ? (
												<File size={18} />
											) : (
												<Folder size={18} />
											)}
											<span>
												{entry.name}
												{entry.outside
													? ` · ${entry.reason || "Outside workspace"}`
													: ""}
											</span>
										</button>
									</li>
								))}
							</ul>
							{!listing.entries.length ? (
								<p>
									{mode === "file"
										? "No files or folders on this page."
										: "No folders on this page."}
								</p>
							) : null}
							{listing.warnings?.length ? (
								<div className="notice">
									<p>Some entries could not be checked:</p>
									<ul>
										{listing.warnings.map((warning) => (
											<li key={warning}>{warning}</li>
										))}
									</ul>
								</div>
							) : null}
							{listing.page > 0 || listing.next_page !== null ? (
								<div className="directory-toolbar">
									<button
										type="button"
										disabled={listing.page === 0}
										onClick={() =>
											void load(listing.path, hidden, listing.page - 1)
										}
									>
										Previous page
									</button>
									<span>
										Page {listing.page + 1} · {listing.total}{" "}
										{mode === "file" ? "entries" : "folders"}
									</span>
									<button
										type="button"
										disabled={listing.next_page === null}
										onClick={() =>
											listing.next_page !== null &&
											void load(listing.path, hidden, listing.next_page)
										}
									>
										Next page
									</button>
								</div>
							) : null}
						</>
					) : null}
				</div>
				<div className="directory-selection">
					{listing ? (
						<p>
							{mode === "file" ? "Selected file:" : "Selected folder:"}{" "}
							<code>
								{mode === "file"
									? listing.file || "Choose a file above"
									: listing.value}
							</code>
						</p>
					) : (
						<p>
							{mode === "file"
								? "Open a folder and choose a file."
								: "Open a folder before selecting it."}
						</p>
					)}
				</div>
			</div>
			<div className="modal-actions">
				<button type="button" onClick={onCancel}>
					Cancel
				</button>
				<button
					type="button"
					className="primary"
					disabled={!listing || busy || (mode === "file" && !listing.file)}
					onClick={() =>
						listing &&
						onSelect(mode === "file" ? listing.file || "" : listing.value)
					}
				>
					{mode === "file" ? "Use this file" : "Use this folder"}
				</button>
			</div>
		</dialog>
	);
}
