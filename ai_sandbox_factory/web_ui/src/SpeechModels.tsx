import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import type { Values } from "./types";

export function SpeechModels({
	values,
	onSelect,
}: {
	values: Values;
	onSelect: (id: string) => void;
}) {
	const source = String(values.voice_input_source || "local");
	const port = source === "local" ? String(values.voice_input_port || "") : "";
	const url = source === "custom" ? String(values.voice_input_url || "") : "";
	const key = JSON.stringify([source, port, url]);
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
			const result = await api<{ models: string[] }>("/api/voice/catalogue", {
				source,
				port,
				url,
			});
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
				disabled={
					current?.busy ||
					(source === "local" && !port) ||
					(source === "custom" && !url)
				}
				onClick={() => void find()}
			>
				{current?.busy ? "Finding speech models…" : "Find speech models"}
			</button>
			<p className="field-help">
				Reads public model metadata from the selected service. No audio or
				credentials are sent. You can also enter a model ID directly.
			</p>
			{current?.error ? (
				<p role="alert" className="error">
					{current.error} Your entered model ID is kept.
				</p>
			) : null}
			{current?.loaded && !current.models.length ? (
				<p role="status">
					This service did not advertise a speech model. Enter its model ID
					directly.
				</p>
			) : null}
			{current?.models.length ? (
				<fieldset className="model-choices">
					<legend>Speech models</legend>
					{current.models.map((id) => (
						<label key={id} className="check-choice">
							<input
								type="radio"
								name="speech-model"
								checked={values.voice_input_model === id}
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
