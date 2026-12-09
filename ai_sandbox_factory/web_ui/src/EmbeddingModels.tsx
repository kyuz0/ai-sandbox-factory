import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import type { Values } from "./types";

export function EmbeddingModels({
	values,
	name,
	instance,
	onSelect,
}: {
	values: Values;
	name: string;
	instance: string;
	onSelect: (id: string) => void;
}) {
	const provider = String(values.knowledge_embedding_provider || "");
	const key = JSON.stringify([name, instance, provider]);
	const request = useRef(0);
	const scope = useRef(key);
	const [state, setState] = useState<{
		key: string;
		busy: boolean;
		models: string[];
		error: string;
		loaded: boolean;
	} | null>(null);
	useEffect(() => {
		return () => {
			request.current += 1;
		};
	}, []);
	useEffect(() => {
		scope.current = key;
		request.current += 1;
	}, [key]);
	const current = state?.key === key ? state : null;
	async function find() {
		const id = ++request.current;
		setState({ key, busy: true, models: [], error: "", loaded: false });
		try {
			const result = await api<{ models: string[] }>(
				`/api/sandboxes/${encodeURIComponent(name)}/embedding-catalogue`,
				{
					instance,
					provider,
				},
			);
			if (request.current === id && scope.current === key)
				setState({
					key,
					busy: false,
					models: result.models,
					error: "",
					loaded: true,
				});
		} catch (error) {
			if (request.current === id && scope.current === key)
				setState({
					key,
					busy: false,
					models: [],
					error: String(error),
					loaded: false,
				});
		}
	}
	return (
		<div className="speech-discovery">
			<button
				type="button"
				disabled={current?.busy || !provider || provider === "@custom"}
				onClick={() => void find()}
			>
				{current?.busy ? "Finding embedding models…" : "Find embedding models"}
			</button>
			<p className="field-help">
				Reads model metadata through this provider’s configured connection. No
				document passages or search queries are sent. You can also enter a model
				ID directly.
			</p>
			{current?.error ? (
				<p role="alert" className="error">
					{current.error} Your entered model ID is kept.
				</p>
			) : null}
			{current?.loaded && !current.models.length ? (
				<p role="status">
					This service did not advertise an embedding model. Enter its model ID
					directly.
				</p>
			) : null}
			{current?.models.length ? (
				<fieldset className="model-choices">
					<legend>Embedding models</legend>
					{current.models.map((id) => (
						<label key={id} className="check-choice">
							<input
								type="radio"
								name="embedding-model"
								checked={values.knowledge_embedding_model === id}
								onChange={() => onSelect(id)}
							/>
							<span>{id}</span>
						</label>
					))}
				</fieldset>
			) : null}
		</div>
	);
}
