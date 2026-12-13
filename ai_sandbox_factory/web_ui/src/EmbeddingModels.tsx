import type { ReactNode } from "react";
import { api } from "./api";
import { ModelDiscovery } from "./ModelDiscovery";
import type { Values } from "./types";

export function EmbeddingModels({
	children,
	values,
	name,
	instance,
	onSelect,
}: {
	children: ReactNode;
	values: Values;
	name: string;
	instance: string;
	onSelect: (id: string) => void;
}) {
	const provider = String(values.knowledge_embedding_provider || "");
	const key = JSON.stringify([name, instance, provider]);
	return (
		<ModelDiscovery
			kind="embedding"
			scopeKey={key}
			selected={values.knowledge_embedding_model}
			disabled={!provider || provider === "@custom"}
			help="Type a model ID or choose one from the service. Looking up models sends no documents or search queries."
			discover={() =>
				api<{ models: string[] }>(
					`/api/sandboxes/${encodeURIComponent(name)}/embedding-catalogue`,
					{ instance, provider },
				)
			}
			onSelect={onSelect}
		>
			{children}
		</ModelDiscovery>
	);
}
