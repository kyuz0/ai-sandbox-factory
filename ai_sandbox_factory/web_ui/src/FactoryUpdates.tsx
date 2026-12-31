import { ChevronDown } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { APIError, api, newID } from "./api";
import { CollectionTable } from "./CollectionTable";
import type { Job } from "./types";
import { useActionError } from "./useActionError";
import "./FactoryUpdates.css";

type Item = {
	name: string;
	state: string;
	profile: string;
	attention: boolean;
	workspace_update?: boolean;
	status: string;
	changes: { label: string; count: number; members: string[] }[];
	effects: string[];
	notes: string[];
};
type Review = { revision: string | null; selected: string[]; items: Item[] };
type Submission = { review: string; invocation: string; selected: string[] };

function savedSubmission(saved: string, storage: string): Submission {
	try {
		const body = JSON.parse(saved);
		if (
			!body?.invocation ||
			!body.review ||
			!Array.isArray(body.selected) ||
			!body.selected.length ||
			!body.selected.every((n: unknown) => typeof n === "string")
		)
			throw Error();
		return body;
	} catch {
		sessionStorage.removeItem(storage);
		throw Error(
			"The saved submission reference is unreadable. Check Jobs before starting a new review.",
		);
	}
}

export function FactoryUpdates({
	root,
	back,
	jobs,
	maintenance,
}: {
	root: string;
	back: () => void;
	jobs: () => void;
	maintenance: (name: string, initialArea?: "Maintenance") => void;
}) {
	const [review, setReview] = useState<Review | null>(null);
	const [selected, setSelected] = useState<string[]>([]);
	const [revision, reload] = useState(0);
	const [error, setError, errorRef] = useActionError<HTMLDivElement>();
	const [existing, setExisting] = useState(false);
	const [pending, setPending] = useState(false);
	const [chosenOnly, showChosen] = useState(false);
	const [retry, setRetry] = useState<Submission | null>(null);
	const saving = useRef(false);
	const storage = "factory-container-submission:" + root;
	const heading = useRef<HTMLHeadingElement>(null);
	useEffect(() => {
		if (revision === 0) heading.current?.focus();
		const controller = new AbortController();
		async function read() {
			try {
				const saved = sessionStorage.getItem(storage);
				const prior = await api<{ jobs: Job[] }>(
					"/api/jobs",
					undefined,
					controller.signal,
				);
				if (controller.signal.aborted) return;
				if (saved) {
					const body = savedSubmission(saved, storage);
					if (prior.jobs.some((j) => j.invocation === body.invocation)) {
						sessionStorage.removeItem(storage);
						setRetry(null);
						setExisting(true);
						return;
					}
					setRetry(body);
					return;
				}
				if (
					prior.jobs.some(
						(j) =>
							j.kind === "container-batch" &&
							["admitted", "running"].includes(j.status),
					)
				) {
					setExisting(true);
					return;
				}
				setExisting(false);
				const value = await api<Review>(
					"/api/container-updates/review",
					{},
					controller.signal,
				);
				if (!controller.signal.aborted) {
					setReview(value);
					setSelected(value.selected);
				}
			} catch (e) {
				if (!controller.signal.aborted) setError(String(e));
			}
		}
		void read();
		return () => controller.abort();
	}, [storage, revision, setError]);
	async function submit() {
		if (saving.current || (!retry && (!review?.revision || !selected.length)))
			return;
		saving.current = true;
		setPending(true);
		setError("");
		try {
			const body = retry ?? {
				review: review?.revision ?? "",
				invocation: newID(),
				selected,
			};
			sessionStorage.setItem(storage, JSON.stringify(body));
			setRetry(body);
			const job = await api<Job>("/api/container-updates/apply", body);
			if (job.invocation !== body.invocation || job.id !== body.review)
				throw Error("Check Jobs for this submission.");
			if (sessionStorage.getItem(storage) === JSON.stringify(body))
				sessionStorage.removeItem(storage);
			if (heading.current) jobs();
		} catch (e) {
			if (!heading.current) return;
			if (e instanceof APIError && e.admission === "not-admitted") {
				sessionStorage.removeItem(storage);
				setRetry(null);
				setReview(null);
				setSelected([]);
			}
			setError(String(e));
		} finally {
			saving.current = false;
			setPending(false);
		}
	}
	const eligible = review?.items.filter((i) => i.status === "available") ?? [];
	const excluded =
		review?.items.filter((i) => i.status !== "available" && i.attention) ?? [];
	const large = eligible.length > 10;
	const effects = [
		...new Set(
			eligible
				.filter((item) => selected.includes(item.name))
				.flatMap((item) => item.effects),
		),
	];
	const current =
		review?.items.filter((i) => i.status !== "available" && !i.attention) ?? [];
	const rows = (items: Item[], include: boolean) =>
		items.map((item) => {
			const components = item.changes
				.map((c) => c.label + (c.count > 1 ? " × " + c.count : ""))
				.join(", ");
			const status = item.profile + " · " + item.state;
			const workspace = item.workspace_update ? (
				<button
					type="button"
					key="workspace"
					onClick={() => maintenance(item.name, "Maintenance")}
				>
					Review workspace update
				</button>
			) : null;
			const troubleshoot = item.attention ? (
				<button
					key={item.name}
					type="button"
					onClick={() => maintenance(item.name)}
				>
					Troubleshooting
				</button>
			) : null;
			return {
				id: item.name,
				name: item.name,
				description: include
					? [components, ...(item.attention ? item.notes : [])].join(". ")
					: item.notes.join(" "),
				detailAction: include || item.attention ? workspace : null,
				error: include && item.attention ? item.notes.join(" ") : undefined,
				version: status,
				details: [
					["Profile and state", status],
					...item.changes.map((c) => [c.label, c.members.join(", ")]),
					["Impact", item.effects.join(" ")],
					[
						"Separate updates",
						include && !item.attention ? item.notes.join(" ") : "",
					],
				] as [string, string][],
				actions: include ? (
					<>
						<label className="factory-include">
							<input
								type="checkbox"
								aria-label={"Include " + item.name}
								checked={selected.includes(item.name)}
								onChange={(e) =>
									setSelected(
										e.target.checked
											? [...selected, item.name]
											: selected.filter((n) => n !== item.name),
									)
								}
							/>{" "}
							Include
						</label>
						{troubleshoot}
					</>
				) : (
					(troubleshoot ?? workspace)
				),
			};
		});
	const count = existing ? 0 : (retry?.selected.length ?? selected.length);
	return (
		<section className="factory-review">
			<h1 ref={heading} tabIndex={-1}>
				Factory-managed containers
			</h1>
			<div className="review-actions">
				<button type="button" onClick={back}>
					Back
				</button>
				{!existing && (retry || eligible.length > 0) ? (
					<button
						className="primary"
						type="button"
						disabled={pending || !count}
						onClick={submit}
					>
						{pending
							? "Submitting…"
							: retry
								? "Retry same submission"
								: "Update Factory containers in " +
									count +
									(count === 1 ? " sandbox" : " sandboxes")}
					</button>
				) : null}
			</div>
			{error ? (
				<div
					className="error action-error"
					role="alert"
					ref={errorRef}
					tabIndex={-1}
				>
					{error}{" "}
					<button
						type="button"
						onClick={() => {
							setError("");
							reload(revision + 1);
						}}
					>
						Check again
					</button>
				</div>
			) : null}
			{existing ? (
				<>
					<p role="status">
						A Factory container update was submitted. Check its results in Jobs.
					</p>
					<button type="button" onClick={() => jobs()}>
						View jobs
					</button>
				</>
			) : retry ? (
				<>
					<p role="status">
						Check Jobs for the submitted selection. Retrying uses the same job
						reference.
					</p>
					<p>{retry.selected.join(", ")}</p>
					<button type="button" onClick={() => jobs()}>
						View jobs
					</button>
				</>
			) : review ? (
				<>
					{eligible.length ? (
						<>
							<p>
								Only the listed containers change. Stopped sandboxes stay
								stopped.
							</p>
							{effects.length ? (
								<p className="factory-impact" role="status">
									{effects.join(" ")}
								</p>
							) : null}
							<div className="factory-tools">
								{large ? (
									<strong aria-live="polite">
										{count} of {eligible.length} selected in total
									</strong>
								) : null}
								<button
									type="button"
									disabled={count === eligible.length}
									onClick={() => setSelected(review.selected)}
								>
									Select all
								</button>
								<button
									type="button"
									disabled={!count && !chosenOnly}
									onClick={() => {
										setSelected([]);
										showChosen(false);
									}}
								>
									Clear all
								</button>
								{large ? (
									<label className="factory-include">
										<input
											type="checkbox"
											checked={chosenOnly}
											onChange={(e) => showChosen(e.target.checked)}
										/>{" "}
										Selected only
									</label>
								) : null}
							</div>
							<CollectionTable
								label="eligible sandboxes"
								showSearch={large}
								keepVersionOnNarrow
								columnLabels={{
									name: "Sandbox",
									description: "Containers",
									version: "Profile · State",
								}}
								rows={rows(
									eligible.filter(
										(i) => !chosenOnly || selected.includes(i.name),
									),
									true,
								)}
								searchHint="Sandbox or container…"
							/>
							<details className="explanation">
								<summary>
									<ChevronDown size={16} aria-hidden="true" />
									How updates work
								</summary>
								<p>
									Factory updates one sandbox at a time. It replaces each listed
									group together, including containers that are already up to
									date.
								</p>
								<p>
									Your workspace, profile services and data stay unchanged.
									Select a sandbox name to see its containers and any separate
									workspace update.
								</p>
							</details>
						</>
					) : (
						<p role="status">No Factory container updates available.</p>
					)}
					{current.length ? (
						<details className="explanation">
							<summary>
								<ChevronDown size={16} aria-hidden="true" />
								No Factory updates needed ({current.length})
							</summary>
							<CollectionTable
								label="current sandboxes"
								showSearch={current.length > 10}
								columnLabels={{
									name: "Sandbox",
									description: "Result",
									version: "Profile · State",
								}}
								rows={rows(current, false)}
							/>
						</details>
					) : null}
					{excluded.length ? (
						<>
							<h2>Needs attention ({excluded.length})</h2>
							<CollectionTable
								label="other results"
								showSearch={excluded.length > 10}
								columnLabels={{
									name: "Sandbox",
									description: "Reason",
									version: "Profile · State",
								}}
								rows={rows(excluded, false)}
								searchHint="Sandbox or reason…"
							/>
						</>
					) : null}
				</>
			) : error ? null : (
				<p role="status">Checking all sandboxes…</p>
			)}
		</section>
	);
}
