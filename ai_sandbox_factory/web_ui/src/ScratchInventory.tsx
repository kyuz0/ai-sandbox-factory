import {
	CircleCheck,
	CirclePause,
	RefreshCw,
	TriangleAlert,
} from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "./api";
import { limits, network, type ScratchSize } from "./ScratchFields";

type Guest = {
	name: string;
	instance?: string;
	state: string;
	error: string;
	ready: boolean;
	command?: string;
	size?: ScratchSize;
	internet: boolean;
	ports: number[];
};

export function ScratchInventory({
	manage,
}: {
	manage: (name: string, instance: string) => void;
}) {
	const [rows, setRows] = useState<Guest[]>([]);
	const [query, setQuery] = useState("");
	const [page, setPage] = useState(0);

	const [loading, setLoading] = useState(true);
	const [error, setError] = useState("");
	const [copied, setCopied] = useState("");
	useEffect(() => {
		if (!loading) return;
		const request = new AbortController();

		setError("");
		setCopied("");
		api<Guest[]>("/api/scratch-vms", undefined, request.signal)
			.then((result) => {
				if (!request.signal.aborted) setRows(result);
			})
			.catch((reason) => {
				if (!request.signal.aborted) setError(String(reason));
			})
			.finally(() => {
				if (!request.signal.aborted) setLoading(false);
			});
		return () => request.abort();
	}, [loading]);
	const matches = rows.filter((row) =>
		row.name.toLowerCase().includes(query.toLowerCase()),
	);
	const count = matches.length;
	const limit = 20;
	const index = Math.min(page, Math.max(0, Math.ceil(count / limit) - 1));
	const start = index * limit;
	return (
		<>
			<header className="page-heading">
				<h1>Scratch VMs</h1>
			</header>
			<div className="table-tools">
				<input
					type="search"
					aria-label="Find a sandbox"
					placeholder="Find a sandbox…"
					value={query}
					onChange={(event) => {
						setQuery(event.target.value);
						setPage(0);
					}}
				/>
				<button
					type="button"
					disabled={loading}
					onClick={() => setLoading(true)}
				>
					<RefreshCw size={18} /> Refresh
				</button>
			</div>
			{loading ? (
				<p role="status">Checking scratch VMs…</p>
			) : error ? (
				<p role="alert" className="error">
					{error} Choose Refresh to retry.
				</p>
			) : (
				<>
					<p role="status">
						{count
							? `${start + 1}–${Math.min(start + limit, count)} of ${count} VMs`
							: rows.length
								? "No matching VMs."
								: "No VMs yet. Open a sandbox’s settings and choose Resources & environment → Scratch VM."}
					</p>
					{count > limit && (
						<div className="row-actions">
							<button
								type="button"
								disabled={index === 0}
								onClick={() => setPage(index - 1)}
							>
								Previous
							</button>
							<button
								type="button"
								disabled={start + limit >= count}
								onClick={() => setPage(index + 1)}
							>
								Next
							</button>
						</div>
					)}
					{count > 0 && (
						<div className="sandbox-table-wrap">
							<table className="sandbox-table vm-table">
								<thead>
									<tr>
										<th>Sandbox</th>
										<th>Status</th>
										<th>Settings</th>
										<th>Actions</th>
									</tr>
								</thead>
								<tbody>
									{matches.slice(start, start + limit).map((row) => {
										const instance = row.instance;
										const command = row.command;
										return (
											<tr key={row.name}>
												<td>
													<strong>{row.name}</strong>
												</td>
												<td>
													<span className="sandbox-status">
														{row.ready ? (
															<>
																<CircleCheck size={16} />
																Running
															</>
														) : row.state === "stopped" ? (
															<>
																<CirclePause size={16} />
																Stopped
															</>
														) : (
															<>
																<TriangleAlert size={16} />
																Check status
															</>
														)}
													</span>
												</td>
												<td>
													{row.size && (
														<>
															{limits(row.size)}
															{(!row.internet || row.ports.length > 0) && (
																<div>{network(row)}</div>
															)}
														</>
													)}
													{row.error && (
														<div className="error">{row.error}</div>
													)}
												</td>
												<td>
													<div className="row-actions">
														{command && (
															<button
																type="button"
																onClick={async () => {
																	try {
																		await navigator.clipboard.writeText(
																			command,
																		);
																		setCopied(row.name);
																	} catch {
																		setCopied(`manual:${row.name}`);
																	}
																}}
															>
																Copy SSH command
															</button>
														)}
														{instance && (
															<button
																type="button"
																onClick={() => manage(row.name, instance)}
															>
																Manage
															</button>
														)}
													</div>
													{command && copied === row.name && (
														<span role="status">
															Copied. Run this command on the Factory host.
														</span>
													)}
													{command && copied === `manual:${row.name}` && (
														<code role="status">{command}</code>
													)}
												</td>
											</tr>
										);
									})}
								</tbody>
							</table>
						</div>
					)}
				</>
			)}
		</>
	);
}
