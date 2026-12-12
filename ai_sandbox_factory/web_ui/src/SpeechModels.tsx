import type { ReactNode } from "react";
import { api } from "./api";
import { ModelDiscovery } from "./ModelDiscovery";
import type { Values } from "./types";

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
	const hint =
		source === "local" && !port
			? "Enter a port to find models, or type a model ID."
			: source === "custom" && !url
				? "Enter a server URL to find models, or type a model ID."
				: "Type a model ID or choose one from the server.";
	return (
		<ModelDiscovery
			kind="speech"
			scopeKey={key}
			selected={values.voice_input_model}
			disabled={(source === "local" && !port) || (source === "custom" && !url)}
			help={`${hint} Discovery sends no audio or credentials.`}
			discover={() =>
				api<{ models: string[] }>("/api/voice/catalogue", { source, port, url })
			}
			onSelect={onSelect}
		>
			{children}
		</ModelDiscovery>
	);
}
