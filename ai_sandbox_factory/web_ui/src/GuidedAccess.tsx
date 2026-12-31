import { ChevronDown } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { api } from "./api";
import {
	accessPreset,
	type Edits,
	effective,
	type Simple,
	usesModel,
	websiteLists,
} from "./guided";
import { NetworkComparison, networkDescription } from "./NetworkComparison";
import { limits, permitted } from "./ScratchFields";
import type { Control, ScratchPolicy, Value, Values } from "./types";

const approvals: Record<string, string> = {
	automatic: "Auto · Let the reviewer decide",
	assisted: "Interactive · Ask if the reviewer declines",
	manual: "Manual · Ask me",
};

interface SitePage {
	domains: string[];
	total: number;
	pages: number;
	page: number;
}

// Inspect the local catalogue without editing the sandbox's network grant.
function WebsiteLists({ categories }: { categories: Map<string, string> }) {
	const [request, setRequest] = useState({ group: "", query: "", page: 1 });
	const [result, setResult] = useState<SitePage | null>(null);
	const [error, setError] = useState("");
	const [loading, setLoading] = useState(false);
	useEffect(() => {
		if (!request.group) return;
		const controller = new AbortController();
		const timer = window.setTimeout(
			async () => {
				try {
					const data = await api<SitePage>(
						"/api/creation/sites",
						request,
						controller.signal,
					);
					if (!controller.signal.aborted) setResult(data);
				} catch (reason) {
					if (!controller.signal.aborted) setError(String(reason));
				} finally {
					if (!controller.signal.aborted) setLoading(false);
				}
			},
			request.query && request.page === 1 ? 200 : 0,
		);
		return () => {
			window.clearTimeout(timer);
			controller.abort();
		};
	}, [request]);
	function load(next: typeof request) {
		setError("");
		setLoading(!!next.group);
		if (next.query !== request.query || next.group !== request.group)
			setResult(null);
		setRequest(next);
	}
	const status =
		loading || !result
			? "Loading websites…"
			: result.total
				? `${result.total} ${result.total === 1 ? "website" : "websites"} · Page ${result.page} of ${result.pages}`
				: request.query
					? "No matches. Clear the filter to see all websites."
					: "No local list available yet.";
	return (
		<details>
			<summary>Included categories ({categories.size})</summary>
			<p>{[...categories.values()].join(" · ")}</p>
			<div className="guided-pair">
				<label>
					<span>Website category</span>
					<select
						value={request.group}
						onChange={(event) =>
							load({ group: event.target.value, query: "", page: 1 })
						}
					>
						<option value="">Choose a category…</option>
						{[...categories].map(([id, label]) => (
							<option key={id} value={id}>
								{label}
							</option>
						))}
					</select>
				</label>
				{request.group && (
					<label>
						<span>Filter websites</span>
						<input
							type="search"
							value={request.query}
							onChange={(event) =>
								load({ ...request, query: event.target.value, page: 1 })
							}
						/>
					</label>
				)}
			</div>
			<p>
				Local lists. Categories can refresh at creation. A leading dot includes
				subdomains.
			</p>
			{error ? (
				<p role="alert">
					{error}{" "}
					<button type="button" onClick={() => load({ ...request })}>
						Retry
					</button>
				</p>
			) : (
				request.group && (
					<>
						<span role="status">{status}</span>
						{result && result.total > 0 && (
							<ul aria-busy={loading}>
								{result.domains.map((domain) => (
									<li key={domain}>{domain}</li>
								))}
							</ul>
						)}
						{result && result.pages > 1 && (
							<div className="guided-pair">
								<button
									type="button"
									disabled={loading || result.page === 1}
									onClick={() => load({ ...request, page: result.page - 1 })}
								>
									Previous
								</button>
								<button
									type="button"
									disabled={loading || result.page >= result.pages}
									onClick={() => load({ ...request, page: result.page + 1 })}
								>
									Next
								</button>
							</div>
						)}
					</>
				)
			)}
		</details>
	);
}

function GuidedScratch({
	config,
	policy,
	change,
}: {
	config: NonNullable<Simple["scratch"]>;
	policy: ScratchPolicy;
	change: (policy: ScratchPolicy) => void;
}) {
	const { allow, internet, auto_network, ports } = policy;
	const delegated =
		allow.length === config.actions.length &&
		config.actions.every((a) => allow.includes(a));
	const custom = !!allow.length && !delegated;
	const erase = allow.includes("reset") || allow.includes("delete");
	const summary = !policy.enabled
		? "Off"
		: delegated
			? "Agent may create, start and stop"
			: permitted(allow, auto_network);

	return (
		<details className="expand-group guided-scratch">
			<summary>
				<ChevronDown size={16} aria-hidden="true" />
				Scratch VM
				<span>
					{summary}
					{policy.enabled && !internet && " · Web off"}
					{policy.enabled &&
						allow.length > 0 &&
						auto_network &&
						" · Agent can change connections"}
				</span>
			</summary>
			<div className="accordion-body">
				<p>
					Root access inside a Linux VM with Docker and Compose. Starts only on
					request. Project files stay separate.
				</p>
				{config.hint && <p className="field-help">{config.hint}</p>}
				<label className="toggle-label">
					<input
						type="checkbox"
						role="switch"
						checked={policy.enabled}
						aria-checked={policy.enabled}
						onChange={(e) => change({ ...policy, enabled: e.target.checked })}
					/>
					<span>Enable Scratch VM</span>
				</label>
				{policy.enabled && (
					<>
						{custom ? (
							<p>
								{erase && (
									<strong>The agent can erase VM files without asking. </strong>
								)}
								Change custom actions in Expert.
							</p>
						) : (
							<label className="toggle-label">
								<input
									type="checkbox"
									checked={delegated}
									onChange={(e) =>
										change({
											...policy,
											allow: e.target.checked ? config.actions : [],
										})
									}
								/>
								<span>Allow create, start and stop without asking</span>
							</label>
						)}
						{!custom && (
							<p className="field-help">
								Reset and delete still need your approval.
							</p>
						)}
						<label className="toggle-label">
							<input
								type="checkbox"
								checked={internet}
								onChange={(e) =>
									change({ ...policy, internet: e.target.checked })
								}
							/>
							<span>Let the VM use the sandbox’s web access</span>
						</label>
						<p className="field-help">
							{limits(policy)}
							{ports.length > 0 &&
								` · VM can reach sandbox ports ${Array.isArray(ports) ? ports.join(", ") : ports}`}
							{auto_network && " · Agent can change connections within limits"}.
							Edit limits and connections in Expert.
						</p>
					</>
				)}
			</div>
		</details>
	);
}

export function GuidedAccess({
	values,
	simple,
	agentName,
	controls,
	edits,
	patch,
	change,
}: {
	values: Values;
	simple: Simple;
	agentName: string;
	controls: Control[];
	edits: Edits;
	patch: (values: Values) => void;
	change: (section: string, key: string, value: Value) => void;
}) {
	const vm = effective(
		controls.find((c) => c.id === "scratch-vm"),
		edits,
		"scratch_vm",
	) as ScratchPolicy | undefined;
	const [confirm, setConfirm] = useState(false);
	const trigger = useRef<HTMLButtonElement>(null);
	const cancel = useRef<HTMLButtonElement>(null);
	const restore = useRef<HTMLButtonElement>(null);
	const unrestricted = values.network === "unrestricted";
	const wasUnrestricted = useRef(unrestricted);
	useLayoutEffect(() => {
		if (confirm) cancel.current?.focus();
		else if (wasUnrestricted.current !== unrestricted)
			(unrestricted ? restore : trigger).current?.focus();
		wasUnrestricted.current = unrestricted;
	}, [confirm, unrestricted]);
	const agent = String(values.primary_agent);
	const model = usesModel(agent);
	const search = controls.find(
		(c) => c.id === (model ? "web-search" : `${agent}-search`),
	);
	const searchKey = model ? "enabled" : `${agent}_web_search`;
	const searching = !!effective(search, edits, searchKey);
	const approve = controls.find(
		(c) => c.id === (model ? "approval-settings" : "primary-approvals"),
	);
	const approvalKey = model ? "approval" : "native_approval";
	const modes =
		approve?.fields.find((f) => f.key === approvalKey)?.choices || [];
	const sites =
		controls
			.find((c) => c.id === "destinations")
			?.fields.find((f) => f.key === "website_groups")?.choices || [];
	const selected = accessPreset(simple, controls, edits);
	const publicWeb = values.network === "public-web";
	const noSites = !publicWeb && !unrestricted && selected?.groups.length === 0;
	const limited = model
		? "Model connections only"
		: "Sign-in and agent services only";
	const descriptions: Record<string, string> = {
		news: "Read news, reference and science sites on the allowed lists.",
		developer: selected?.id.endsWith("-previous")
			? "Saved list without Docker Hub. Clear and reselect to include it."
			: "Access Docker Hub, GitHub, Python, npm, Rust and Read the Docs.",
	};
	function restrict(groups?: string[]) {
		setConfirm(false);
		if (groups) change("destinations", "website_groups", groups);
		if (unrestricted) patch({ network: "allowlist" });
	}
	return (
		<>
			<fieldset>
				<legend>Which sites can {agentName} reach?</legend>
				{!unrestricted && (
					<label className="toggle-label">
						<input
							type="checkbox"
							checked={publicWeb}
							onChange={(event) =>
								patch({
									network: event.target.checked ? "public-web" : "allowlist",
								})
							}
						/>
						<span>All public websites</span>
					</label>
				)}
				{publicWeb ? (
					<p className="field-help" role="status">
						{networkDescription("public-web")}
					</p>
				) : unrestricted ? (
					<div className="guided-warning">
						<p role="status">
							<strong>Unrestricted access</strong> · Any reachable site or
							service, including your local network.
						</p>
						<div className="guided-pair">
							<button
								type="button"
								className="guided-restore"
								ref={restore}
								onClick={() => restrict(selected?.groups)}
							>
								Restore restrictions
							</button>
							<span>
								{selected?.id === "model"
									? limited
									: (selected?.label ?? "Custom sites")}
							</span>
						</div>
					</div>
				) : selected ? (
					<>
						<p className="field-help" role="status">
							{noSites ? (
								<>
									<strong>{limited}</strong> · No other websites or search.
								</>
							) : (
								"Choose either list or both. Clear both to block other websites and search."
							)}
						</p>
						<div className="guided-options">
							{websiteLists(simple, selected.groups).map(
								({ id, label, checked, next }) => (
									<label key={id}>
										<input
											type="checkbox"
											value={id}
											aria-labelledby={`web-${id}-label`}
											aria-describedby={`web-${id}-help`}
											checked={checked}
											onChange={() => restrict(next)}
										/>
										<span>
											<strong id={`web-${id}-label`}>{label}</strong>
											<span id={`web-${id}-help`}>{descriptions[id]}</span>
										</span>
									</label>
								),
							)}
						</div>
					</>
				) : (
					<p>Custom websites are configured in Expert.</p>
				)}
			</fieldset>
			{!unrestricted && (
				<div className="guided-links">
					{!publicWeb && selected?.groups.length ? (
						<WebsiteLists
							key={selected.id}
							categories={
								new Map(
									selected.groups.map((group) => [
										group,
										sites.find(([, id]) => id === group)?.[0] || group,
									]),
								)
							}
						/>
					) : null}
					{!noSites && !publicWeb && (
						<span>Allowed sites can receive uploads.</span>
					)}
					<button
						type="button"
						className="text-button"
						ref={trigger}
						aria-expanded={confirm}
						onClick={() => setConfirm(!confirm)}
					>
						Allow unrestricted access…
					</button>
				</div>
			)}
			<NetworkComparison />
			{confirm && (
				<div className="guided-warning">
					<strong>Remove website restrictions?</strong>
					<p>
						{agentName} could send data to any reachable service, including your
						local network. Folder and approval rules stay the same.
					</p>
					<div className="guided-pair">
						<button
							type="button"
							ref={cancel}
							onClick={() => {
								setConfirm(false);
								trigger.current?.focus();
							}}
						>
							Keep restrictions
						</button>
						<button
							type="button"
							className="danger"
							onClick={() => {
								patch({ network: "unrestricted" });
								setConfirm(false);
							}}
						>
							Remove restrictions
						</button>
					</div>
				</div>
			)}
			{search ? (
				<div className="guided-search">
					<label className="toggle-label">
						<input
							type="checkbox"
							checked={searching}
							disabled={noSites && !searching}
							aria-describedby="guided-search-help"
							onChange={(event) =>
								change(search.id, searchKey, event.target.checked)
							}
						/>
						<span>
							{model ? "Use web search via Exa" : `Use ${agentName} web search`}
						</span>
					</label>
					<p className="field-help" id="guided-search-help">
						{noSites
							? searching
								? "Turn off search, choose a website list or allow all public websites."
								: "Choose a website list or allow all public websites to enable search."
							: model
								? "Search queries go to Exa. Direct visits follow the website rules above."
								: "Search queries go to the agent’s search service."}
					</p>
				</div>
			) : (
				<p>OpenCode controls search within these network rules.</p>
			)}
			{approve && modes.length ? (
				<div className="guided-select">
					<label htmlFor="guided-approval">
						When an action needs permission
					</label>
					<select
						id="guided-approval"
						value={String(effective(approve, edits, approvalKey))}
						onChange={(event) =>
							change(approve.id, approvalKey, event.target.value)
						}
					>
						{modes
							.filter(([, id]) => id !== "off")
							.map(([label, id]) => (
								<option key={id} value={id}>
									{agent === "pi" ? approvals[id] || label : label}
								</option>
							))}
					</select>
				</div>
			) : (
				<p className="guided-choice">
					{agent === "hermes"
						? "Hermes controls tool permissions inside the sandbox."
						: "OpenCode asks before using the shell, accessing external folders or making build edits."}
				</p>
			)}
			{vm && simple.scratch && (
				<GuidedScratch
					config={simple.scratch}
					policy={vm}
					change={(value) => change("scratch-vm", "scratch_vm", value)}
				/>
			)}
		</>
	);
}
