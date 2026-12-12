import { type ReactNode, useEffect, useRef, useState } from "react";
import { api } from "./api";
import type { Values } from "./types";
import { useActionError } from "./useActionError";

export function SpeechModels({
	children,
	values,
	onSelect,
}: {
	children: ReactNode;
	values: Values;
	onSelect: (id: string) => void;
}) {
	const source = String(values.voice_input_source || "local");
	const port = source === "local" ? String(values.voice_input_port || "") : "";
	const url = source === "custom" ? String(values.voice_input_url || "") : "";
	const key = JSON.stringify([source, port, url]);
	const [error, setError, errorRef] = useActionError<HTMLParagraphElement>();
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
		setError("");
		request.current += 1;
	}, [key, setError]);
	const current = state?.key === key ? state : null;
	async function find() {
		const id = ++request.current;
		setError("");
		setState({ key, busy: true, models: [], loaded: false });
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

					loaded: true,
				});
		} catch (reason) {
			if (request.current === id && scope.current === key) {
				setState(null);
				setError(reason instanceof Error ? reason.message : String(reason));
			}
		}
	}
	return (
		<div className="speech-model">
			<div className="speech-model-entry">
				{children}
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
			</div>
			<p className="field-help">
				{source === "local" && !port
					? "Enter a port to find models, or type a model ID."
					: source === "custom" && !url
						? "Enter a server URL to find models, or type a model ID."
						: "Type a model ID or choose one from the server."}{" "}
				Discovery sends no audio or credentials.
			</p>
			{error ? (
				<p role="alert" className="error" ref={errorRef} tabIndex={-1}>
					{error} Your model ID is unchanged.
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
