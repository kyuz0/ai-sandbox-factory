import { type ReactNode, useEffect, useRef, useState } from "react";
import { useActionError } from "./useActionError";

export function ModelDiscovery({
	children,
	kind,
	scopeKey: key,
	selected,
	disabled,
	help,
	discover,
	onSelect,
}: {
	children: ReactNode;
	kind: "speech" | "embedding";
	scopeKey: string;
	selected: unknown;
	disabled: boolean;
	help: string;
	discover: () => Promise<{ models: string[] }>;
	onSelect: (id: string) => void;
}) {
	const [error, setError, errorRef] = useActionError<HTMLParagraphElement>();
	const [query, setQuery] = useState("");
	const [page, setPage] = useState(0);
	const request = useRef(0);
	const scope = useRef(key);
	const [state, setState] = useState<{
		key: string;
		busy: boolean;
		models: string[];
		loaded: boolean;
	} | null>(null);
	useEffect(() => {
		return () => {
			request.current += 1;
		};
	}, []);
	useEffect(() => {
		scope.current = key;
		setQuery("");
		setPage(0);
		setState(null);
		setError("");
		request.current += 1;
	}, [key, setError]);
	const current = state?.key === key ? state : null;
	const models = current?.models ?? [];
	const pageSize = 8;
	const searchable = models.length > pageSize;
	const matches = searchable
		? models.filter((model) =>
				model.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()),
			)
		: models;
	const pages = Math.ceil(matches.length / pageSize);
	const index = Math.min(page, Math.max(0, pages - 1));
	const start = index * pageSize;
	async function find() {
		const id = ++request.current;
		setError("");
		setState({ key, busy: true, models: current?.models ?? [], loaded: false });
		try {
			const result = await discover();
			if (request.current === id && scope.current === key)
				setState({
					key,
					busy: false,
					models: result.models,
					loaded: true,
				});
		} catch (reason) {
			if (request.current === id && scope.current === key) {
				setState(current);
				setError(reason instanceof Error ? reason.message : String(reason));
			}
		}
	}
	return (
		<div className="model-discovery">
			<div className="model-discovery-entry">
				{children}
				<button
					type="button"
					disabled={current?.busy || disabled}
					onClick={() => void find()}
				>
					{current?.busy ? `Finding ${kind} models…` : `Find ${kind} models`}
				</button>
			</div>
			<p className="field-help">{help}</p>
			{error ? (
				<p role="alert" className="error" ref={errorRef} tabIndex={-1}>
					{error} Your model ID is unchanged.
				</p>
			) : null}
			{current?.loaded && !current.models.length ? (
				<p role="status">
					No {kind} models found. Enter the model ID directly.
				</p>
			) : null}
			{current?.models.length ? (
				<fieldset className="model-choices">
					<legend>
						{kind === "speech" ? "Speech models" : "Embedding models"}
					</legend>
					{searchable ? (
						<label className="field">
							<span>Search {kind} models</span>
							<input
								type="search"
								value={query}
								onChange={(event) => {
									setQuery(event.target.value);
									setPage(0);
								}}
							/>
						</label>
					) : null}
					{matches.slice(start, start + pageSize).map((id) => (
						<label key={id} className="check-choice">
							<input
								type="radio"
								name={`${kind}-model`}
								checked={selected === id}
								onChange={() => onSelect(id)}
							/>
							<span>{id}</span>
						</label>
					))}
					{searchable ? (
						<p className="field-help" role="status">
							{matches.length
								? `${start + 1}–${Math.min(start + pageSize, matches.length)} of ${matches.length} models`
								: "No matching models. Try another search."}
						</p>
					) : null}
					{pages > 1 ? (
						<nav
							className="collection-pages"
							aria-label={`${kind} model pages`}
						>
							<button
								type="button"
								disabled={!index}
								onClick={() => setPage(index - 1)}
							>
								Previous
							</button>
							<button
								type="button"
								disabled={index + 1 >= pages}
								onClick={() => setPage(index + 1)}
							>
								Next
							</button>
						</nav>
					) : null}
				</fieldset>
			) : null}
		</div>
	);
}
