import {
	ArrowLeft,
	Ban,
	CircleCheck,
	CircleHelp,
	CircleMinus,
	CirclePause,
	CircleX,
	Clock,
	RefreshCw,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { APIError, api } from "./api";
import { Tabs } from "./Tabs";
import "./ActivityView.css";

type Copy = {
	id: string;
	name: string;
	time: string;
	count: number;
	size: number;
};
type Entry = {
	sandbox: string;
	time: string;
	type: string;
	outcome: string;
	target: string;
	method?: string;
	result?: string;
	status?: number;
	request_id?: string;
	approved?: string;
	requested?: string;
};
type Page = {
	total: number;
	page: number;
	page_size: number;
	errors: string[];
};
type Snapshot = Page & {
	rows: Entry[];
	notes: string[];
	interrupted: boolean;
	read_at: string;
	last_network?: string;
	direct: number;
	selected: number;
	sandboxes: Record<string, string>;
	outcomes: Record<string, string[]>;
};
type Copies = Page & { rows: Copy[] };
const initial = { kind: "", outcome: "", search: "", number: 1 };
const time = (stamp: string) => new Date(stamp).toLocaleString();
const title = (value: string) =>
	value.charAt(0).toUpperCase() + value.slice(1).replaceAll("_", " ");

function Outcome({ value }: { value: string }) {
	const success = [
		"applied",
		"allowed",
		"already_satisfied",
		"created",
		"started",
		"stopped",
		"rebuilt",
		"updated",
	].includes(value);
	const waiting = ["applying", "pending"].includes(value);
	const Icon =
		value === "cancelled"
			? CircleMinus
			: value === "blocked"
				? Ban
				: value === "interrupted"
					? CirclePause
					: success
						? CircleCheck
						: waiting
							? Clock
							: value === "unknown"
								? CircleHelp
								: CircleX;
	return (
		<span
			className="job-status"
			data-status={
				value === "cancelled"
					? "cancelled"
					: value === "interrupted"
						? "uncertain"
						: success
							? "succeeded"
							: waiting
								? "running"
								: value === "unknown"
									? "uncertain"
									: "failed"
			}
		>
			<Icon size={16} aria-hidden="true" />
			{title(value)}
		</span>
	);
}

function Details({
	row,
	close,
	onRequest,
}: {
	row: Entry;
	close: () => void;
	onRequest?: () => void;
}) {
	const ref = useRef<HTMLDialogElement>(null);
	useEffect(() => {
		const dialog = ref.current;
		dialog?.showModal();
		return () => dialog?.close();
	}, []);
	return (
		<dialog
			ref={ref}
			className="modal collection-details"
			aria-labelledby="activity-title"
			onCancel={(event) => {
				event.preventDefault();
				event.stopPropagation();
				ref.current?.close();
				close();
			}}
		>
			<header className="modal-heading">
				<h2 id="activity-title">{title(row.type)} details</h2>
				<button
					type="button"
					onClick={() => {
						ref.current?.close();
						close();
					}}
				>
					Close
				</button>
			</header>
			<section className="modal-body" aria-label="Activity details">
				<Outcome value={row.outcome} />
				<dl>
					{[
						["Sandbox", row.sandbox],
						["Target", row.target],
						["Recorded", time(row.time)],
						["Method", row.method],
						["HTTP status", row.status?.toString()],
						["Gateway result", row.result],
						["Requested", row.requested && time(row.requested)],
						["Approved", row.approved && time(row.approved)],
						["Request ID", row.request_id],
					].map(([label, value]) =>
						value ? (
							<div key={label}>
								<dt>{label}</dt>
								<dd>{value}</dd>
							</div>
						) : null,
					)}
				</dl>
				{onRequest && (
					<button type="button" onClick={onRequest}>
						Review request
					</button>
				)}
			</section>
		</dialog>
	);
}

function Pages({ data, go }: { data: Page; go: (n: number) => void }) {
	const first = (data.page - 1) * data.page_size;
	return (
		<div className="activity-bar">
			<span role="status">
				{data.total
					? first +
						1 +
						"–" +
						Math.min(first + data.page_size, data.total) +
						" of "
					: ""}
				{data.total} matches
			</span>
			{data.total > data.page_size && (
				<>
					<button
						type="button"
						disabled={data.page <= 1}
						onClick={() => go(data.page - 1)}
					>
						Previous
					</button>
					<button
						type="button"
						disabled={first + data.page_size >= data.total}
						onClick={() => go(data.page + 1)}
					>
						Next
					</button>
				</>
			)}
		</div>
	);
}

export function ActivityView({
	startSaved,
	name,
	instance,
	onRequest,
	onBack,
}: {
	name: string;
	instance: string;
	startSaved?: boolean;
	onRequest: (name: string, id: string) => void;
	onBack: () => void;
}) {
	const [tab, setTab] = useState(startSaved ? "saved" : "recent");
	const [recent, setRecent] = useState({
		...initial,
		name: startSaved ? "" : name,
		instance,
		identity: "",
	});
	const [saved, setSaved] = useState({
		view: "saved",
		number: 1,
		search: startSaved ? name : "",
	});
	const [copy, setCopy] = useState<Copy>();
	const [filter, setFilter] = useState({ ...initial, saved: "" });
	const [snapshot, setSnapshot] = useState<{
		key: object;
		version: number;
		data: Snapshot | Copies;
	}>();
	const [choices, setChoices] = useState<Record<string, string>>({});
	const [types, setTypes] = useState<Record<string, string[]>>({});
	const [version, setVersion] = useState(0);
	const [loading, setLoading] = useState(true);
	const [error, setError] = useState("");
	const [entry, setEntry] = useState<Entry>();
	const [removing, setRemoving] = useState(false);
	const confirm = useRef<HTMLDialogElement>(null);
	const trigger = useRef<HTMLButtonElement | null>(null);
	const back = useRef<HTMLButtonElement>(null);
	const live = tab === "recent";
	const list = !live && !copy;
	const fields = live ? recent : filter;
	const body = live ? recent : list ? saved : filter;
	const data = snapshot?.key === body ? snapshot.data : undefined;
	const records = !list && data && "outcomes" in data ? data : undefined;
	const copies = list && data && !("outcomes" in data) ? data : undefined;
	useEffect(() => {
		const controller = new AbortController();
		setLoading(true);
		setError("");
		const load = window.setTimeout(
			() => {
				void api<Snapshot | Copies>("/api/activity", body, controller.signal)
					.then((result) => {
						if (controller.signal.aborted) return;
						if ("outcomes" in result) {
							if (live) setChoices(result.sandboxes);
							setTypes(result.outcomes);
						}
						setSnapshot({ key: body, data: result, version });
					})
					.catch((reason) => {
						if (controller.signal.aborted) return;
						if (reason instanceof APIError && reason.status < 500)
							setSnapshot(undefined);
						setError(String(reason.message || reason));
					})
					.finally(() => {
						if (!controller.signal.aborted) setLoading(false);
					});
			},
			body.search ? 200 : 0,
		);
		return () => {
			window.clearTimeout(load);
			controller.abort();
		};
	}, [body, live, version]);

	function change(update: Partial<typeof initial>) {
		const next = { number: 1, ...update };
		if (list) setSaved({ ...saved, ...next });
		else if (live) setRecent({ ...recent, ...next });
		else setFilter({ ...filter, ...next });
	}
	function reset() {
		if (live) setRecent({ ...initial, name: "", instance: "", identity: "" });
		else if (list) setSaved({ view: "saved", number: 1, search: "" });
		else setFilter({ ...initial, saved: filter.saved });
	}
	function closeCopy() {
		setCopy(undefined);
		confirm.current?.close();
		setSnapshot(undefined);
		back.current?.focus();
	}
	async function remove(item: Copy) {
		setRemoving(true);
		try {
			await api("/api/activity/remove", { id: item.id, confirmation: item.id });
			closeCopy();
		} catch (reason) {
			setError(reason instanceof Error ? reason.message : String(reason));
			confirm.current?.close();
		} finally {
			setRemoving(false);
		}
	}
	const outcomes = fields.kind
		? types[fields.kind] || []
		: Object.values(types).flat();
	return (
		<div className="activity-view">
			<h1>Activity</h1>
			<div className="activity-bar">
				<button type="button" ref={back} onClick={onBack}>
					<ArrowLeft size={16} />
					Sandboxes
				</button>
			</div>
			<Tabs
				label="Activity"
				items={[
					{ id: "recent", label: "Recent" },
					{ id: "saved", label: "Saved" },
				]}
				selected={tab}
				onSelect={(value) => {
					if (!removing) {
						confirm.current?.close();
						setTab(value);
					}
				}}
			>
				{!live && copy && (
					<div className="activity-bar">
						<button type="button" disabled={removing} onClick={closeCopy}>
							<ArrowLeft size={16} />
							Saved copies
						</button>
						<strong>
							{copy.name} · {time(copy.time)}
						</strong>
						<button type="button" onClick={() => confirm.current?.showModal()}>
							Delete saved copy
						</button>
						<dialog
							className="modal"
							aria-labelledby="remove-copy"
							ref={confirm}
						>
							<header className="modal-heading">
								<h2 id="remove-copy">Delete saved copy?</h2>
								<button
									type="button"
									disabled={removing}
									onClick={() => confirm.current?.close()}
								>
									Cancel
								</button>
							</header>
							<section className="modal-body">
								<p>
									Permanently delete {copy.count} activity records saved for{" "}
									<strong>{copy.name}</strong> on {time(copy.time)}?
								</p>
							</section>
							<div className="modal-actions">
								<button
									type="button"
									className="danger"
									disabled={removing}
									onClick={() => void remove(copy)}
								>
									Confirm deletion
								</button>
							</div>
						</dialog>
					</div>
				)}
				<div className="collection-tools activity-filters">
					{live && (
						<label>
							<span>Sandbox</span>
							<select
								value={recent.name}
								onChange={(event) => {
									const name = event.target.value;
									setRecent({
										...recent,
										name,
										instance: "",
										identity: choices[name] || "",
										number: 1,
									});
								}}
							>
								<option value="">All sandboxes</option>
								{recent.name && !choices[recent.name] && (
									<option>{recent.name}</option>
								)}
								{Object.keys(choices).map((value) => (
									<option key={value}>{value}</option>
								))}
							</select>
						</label>
					)}
					{!list && (
						<>
							<label>
								<span>Activity type</span>
								<select
									value={fields.kind}
									onChange={(event) => {
										const kind = event.target.value;
										change({
											kind,
											outcome:
												kind && !types[kind]?.includes(fields.outcome)
													? ""
													: fields.outcome,
										});
									}}
								>
									<option value="">All types</option>
									{Object.keys(types).map((kind) => (
										<option key={kind} value={kind}>
											{title(kind)}
										</option>
									))}
								</select>
							</label>
							<label>
								<span>Outcome</span>
								<select
									value={fields.outcome}
									onChange={(event) => change({ outcome: event.target.value })}
								>
									<option value="">All outcomes</option>
									{outcomes.map((value) => (
										<option key={value} value={value}>
											{title(value)}
										</option>
									))}
								</select>
							</label>
						</>
					)}
					<label>
						<span>Search</span>
						<input
							type="search"
							value={body.search}
							maxLength={512}
							placeholder={list ? "Sandbox name" : "Search activity"}
							onChange={(event) => change({ search: event.target.value })}
						/>
					</label>
				</div>
				<div className="activity-bar">
					<button type="button" onClick={reset}>
						Clear filters
					</button>
					<button
						type="button"
						disabled={loading}
						onClick={() => setVersion((value) => value + 1)}
					>
						<RefreshCw size={16} />
						Refresh
					</button>
					{loading ? (
						<span role="status">Reading activity…</span>
					) : (
						records && <span>Read {time(records.read_at)}</span>
					)}
				</div>
				{error && (
					<div className="error" role="alert">
						{error}
						<button type="button" onClick={() => setError("")}>
							Dismiss
						</button>
					</div>
				)}
				{data && !loading && snapshot?.version !== version && (
					<p role="status">Showing earlier results. Refresh to try again.</p>
				)}
				{data && data.errors.length > 0 && (
					<details open>
						<summary>
							Partial results · {data.errors.length} unavailable
						</summary>
						{data.errors.map((message) => (
							<p key={message}>{message}</p>
						))}
					</details>
				)}
				{records && (
					<>
						{(!fields.kind || fields.kind === "network") && (
							<p className="quiet">
								{live &&
									records.selected +
										" selected · " +
										records.direct +
										" with direct access. "}
								Direct traffic is not recorded. Network history can have gaps.{" "}
								{records.last_network &&
									"Last recorded connection " + time(records.last_network)}
							</p>
						)}
						{records.interrupted && (
							<p className="notice" role="status">
								Recording was interrupted. Some activity may be missing.
							</p>
						)}
						{records.notes.length > 0 && (
							<details>
								<summary>Coverage details ({records.notes.length})</summary>
								{records.notes.map((note) => (
									<p key={note}>{note}</p>
								))}
							</details>
						)}
					</>
				)}
				{data && <Pages data={data} go={(number) => change({ number })} />}
				{data?.total === 0 && (
					<p>
						{body.search || (!list && (fields.kind || fields.outcome))
							? "No matches. Try clearing filters."
							: list
								? "No saved copies. Choose Preserve activity history when deleting a sandbox to keep a copy here."
								: "No activity recorded."}
					</p>
				)}
				<div className="collection-table activity-table">
					{copies && copies.total > 0 && (
						<table className="activity-copies" aria-label="Saved activity">
							<thead>
								<tr>
									<th>Sandbox</th>
									<th>Saved</th>
									<th>Records</th>
									<th>Size</th>
									<th>Actions</th>
								</tr>
							</thead>
							<tbody>
								{copies.rows.map((item) => (
									<tr key={item.id}>
										<th scope="row">{item.name}</th>
										<td>{time(item.time)}</td>
										<td>{item.count}</td>
										<td>{Math.ceil(item.size / 1024)} KiB</td>
										<td>
											<button
												type="button"
												onClick={() => {
													setFilter({ ...initial, saved: item.id });
													setCopy(item);
													back.current?.focus();
												}}
											>
												Open
											</button>
										</td>
									</tr>
								))}
							</tbody>
						</table>
					)}
					{records && records.total > 0 && (
						<table className="activity-records" aria-label="Activity records">
							<thead>
								<tr>
									<th>Time</th>
									<th>Sandbox</th>
									<th>Type</th>
									<th>Target</th>
									<th>Outcome</th>
									<th>Details</th>
								</tr>
							</thead>
							<tbody>
								{records.rows.map((row, index) => (
									<tr key={row.request_id || row.time + ":" + index}>
										<td>{time(row.time)}</td>
										<th scope="row">{row.sandbox}</th>
										<td>{title(row.type)}</td>
										<td>{row.target}</td>
										<td>
											<Outcome value={row.outcome} />
										</td>
										<td>
											<button
												type="button"
												onClick={(event) => {
													trigger.current = event.currentTarget;
													setEntry(row);
												}}
											>
												Details
											</button>
										</td>
									</tr>
								))}
							</tbody>
						</table>
					)}
				</div>
			</Tabs>
			{entry && (
				<Details
					row={entry}
					close={() => {
						setEntry(undefined);
						trigger.current?.focus();
					}}
					onRequest={
						!loading &&
						snapshot?.version === version &&
						live &&
						entry.outcome === "pending" &&
						entry.request_id
							? () => onRequest(entry.sandbox, entry.request_id || "")
							: undefined
					}
				/>
			)}
		</div>
	);
}
