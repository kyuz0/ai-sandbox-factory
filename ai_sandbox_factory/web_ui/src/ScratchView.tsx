import {
	ArrowLeft,
	ChevronDown,
	CircleCheck,
	CircleDashed,
	CirclePause,
	LoaderCircle,
	RefreshCw,
	TriangleAlert,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import {
	LifecycleView,
	type ScratchAction,
	type ScratchParams,
} from "./LifecycleView";
import {
	limits,
	NetworkFields,
	network,
	permitted,
	type ScratchNetwork,
	type ScratchSize,
	SizeFields,
} from "./ScratchFields";
import type { Job, ScratchPolicy } from "./types";
import { useActionError } from "./useActionError";

interface Status {
	state: "absent" | "running" | "stopped" | "uncertain";
	error: string;
	revision: string;
	ssh: string;
	ready: boolean;
	dispatcher: boolean;
	policy: ScratchPolicy;
	size: ScratchSize;
	internet: boolean;
	ports: number[];
}
export function ScratchView({
	name,
	instance,
	onBack,
	onJob,
}: {
	name: string;
	instance: string;
	onBack: () => void;
	onJob: (job: Job) => void;
}) {
	const [status, setStatus] = useState<Status | null>(null);
	const [error, setError, errorRef] = useActionError<HTMLDivElement>();
	const [version, setVersion] = useState(0);
	const [review, setReview] = useState<{
		action: ScratchAction;
		params?: ScratchParams;
	} | null>(null);
	const setAction = (action: ScratchAction, params?: ScratchParams) =>
		setReview({ action, params });
	const [connections, setConnections] = useState<Partial<ScratchNetwork>>({});
	const [size, setSize] = useState<Partial<ScratchSize>>({});
	const back = useRef<HTMLButtonElement>(null);
	const refresh = () => {
		setVersion((v) => v + 1);
	};
	useEffect(() => {
		if (version > 0) {
			setStatus(null);
			setError("");
		}
		let active = true;
		void api<Status>(
			`/api/sandboxes/${encodeURIComponent(name)}/scratch-status`,
			{ instance },
		)
			.then((result) => {
				if (active) setStatus(result);
			})
			.catch((reason) => {
				if (active)
					setError(reason instanceof Error ? reason.message : String(reason));
			});
		return () => {
			active = false;
		};
	}, [name, instance, setError, version]);
	useEffect(() => {
		if (!review) back.current?.focus();
	}, [review]);
	if (review && status)
		return (
			<LifecycleView
				name={name}
				instance={instance}
				revision={status.revision}
				params={review.params}
				action={review.action}
				onBack={() => {
					setReview(null);
					refresh();
				}}
				onJob={onJob}
			/>
		);
	const current = status && {
		internet: status.internet,
		ports: status.ports,
		...connections,
	};
	const exists = status?.state === "running" || status?.state === "stopped";
	return (
		<div className="lifecycle-detail">
			<h1>Scratch VM</h1>
			<p className="subtitle">{name}</p>
			<div className="review-actions">
				<button type="button" ref={back} onClick={onBack}>
					<ArrowLeft size={18} />
					Back
				</button>
				<button type="button" onClick={refresh} disabled={!status && !error}>
					<RefreshCw size={18} />
					Refresh
				</button>
			</div>
			{error ? (
				<div role="alert" ref={errorRef} tabIndex={-1} className="error">
					{error}
				</div>
			) : !status ? (
				<p role="status">
					<LoaderCircle className="spin" size={18} /> Reading VM status…
				</p>
			) : (
				<>
					<section className="form-section">
						<h2 className="scratch-state">
							{status.state === "absent" ? (
								<>
									<CircleDashed />
									No VM yet
								</>
							) : status.state === "stopped" ? (
								<>
									<CirclePause />
									Stopped
								</>
							) : status.state === "running" && status.ready ? (
								<>
									<CircleCheck />
									Running
								</>
							) : (
								<>
									<TriangleAlert />
									Check VM status
								</>
							)}
						</h2>
						{status.error && <p className="error">{status.error}</p>}
						{status.state === "uncertain" ? (
							<button
								type="button"
								onClick={() => setAction("scratch-recover")}
							>
								Recover VM…
							</button>
						) : (
							<>
								<p>{limits(status.size)}</p>
								<p>
									{status.state === "running"
										? network(status)
										: `On start · ${network(status)}`}
								</p>
								{status.ready && (
									<p>
										Connect as root from the sandbox with{" "}
										<code>ssh {status.ssh}</code>.
									</p>
								)}
								<div className="scratch-buttons">
									{status.state === "absent" ? (
										<button
											type="button"
											className="primary"
											onClick={() => setAction("scratch-create")}
										>
											Create VM…
										</button>
									) : status.state === "running" ? (
										<button
											type="button"
											onClick={() => setAction("scratch-stop")}
										>
											Stop VM
										</button>
									) : (
										<button
											type="button"
											className="primary"
											onClick={() => setAction("scratch-start")}
										>
											Start VM
										</button>
									)}
								</div>
							</>
						)}
					</section>
					<section className="form-section">
						<h2>Agent requests</h2>
						<p>{permitted(status.policy.allow)}</p>
						<p>
							Network changes ·{" "}
							{status.policy.auto_network
								? "Within approved limits"
								: "Ask first"}
						</p>
						{(!!status.policy.allow.length || status.policy.auto_network) && (
							<p>
								{status.dispatcher
									? "Factory is listening for requests."
									: "Factory is not listening for automatic requests."}
							</p>
						)}
					</section>
					{exists &&
						current &&
						(status.policy.internet || status.policy.ports.length > 0) && (
							<details className="expand-group scratch-options">
								<summary>
									<ChevronDown size={18} />
									Connections<span>{network(current)}</span>
								</summary>
								<div className="accordion-body scratch-network">
									<NetworkFields
										value={current}
										set={(change) =>
											setConnections((previous) => ({ ...previous, ...change }))
										}
										policy={status.policy}
									/>
									<p className="field-help">
										Change active connections within the limits in Settings.
										This reconnects running services.
									</p>
									<button
										type="button"
										disabled={network(current) === network(status)}
										onClick={() => setAction("scratch-network", current)}
									>
										Review connections
									</button>
								</div>
							</details>
						)}
					{status.state === "stopped" && (
						<details className="expand-group scratch-options">
							<summary>
								<ChevronDown size={18} />
								Resize VM<span>{limits({ ...status.size, ...size })}</span>
							</summary>
							<div className="accordion-body">
								<SizeFields
									value={{ ...status.size, ...size }}
									set={(change) =>
										setSize((previous) => ({ ...previous, ...change }))
									}
								/>
								<p className="field-help">The existing disk can only grow.</p>
								<button
									type="button"
									disabled={
										limits({ ...status.size, ...size }) === limits(status.size)
									}
									onClick={() =>
										setAction("scratch-resize", {
											cpus: Number(size.cpus ?? status.size.cpus),
											memory_gib: Number(
												size.memory_gib ?? status.size.memory_gib,
											),
											disk_gib: Number(size.disk_gib ?? status.size.disk_gib),
										})
									}
								>
									Review resize
								</button>
							</div>
						</details>
					)}
					{exists && (
						<section className="form-section">
							<h2>Erase VM data</h2>
							<p>
								Both actions erase the VM disk. Your workspace and chats stay
								intact.
							</p>
							<div className="scratch-buttons">
								<button
									type="button"
									className="danger"
									onClick={() => setAction("scratch-reset")}
								>
									Reset VM…
								</button>
								<button
									type="button"
									className="danger"
									onClick={() => setAction("scratch-delete")}
								>
									Delete VM…
								</button>
							</div>
						</section>
					)}
				</>
			)}
		</div>
	);
}
