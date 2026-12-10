import { ArrowLeft, LoaderCircle } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";

interface Recipe {
	name: string;
	instance: string;
	title: string;
	notes: string[];
	commands: string;
}
export function CLIRecipeView({
	name,
	instance,
	onBack,
}: {
	name: string;
	instance: string;
	onBack: () => void;
}) {
	const [recipe, setRecipe] = useState<Recipe | null>(null);
	const [error, setError] = useState("");
	const [feedback, setFeedback] = useState("");
	const [loading, setLoading] = useState(true);
	const [copying, setCopying] = useState(false);
	const owner = useRef(0);
	const read = useCallback(() => {
		const key = ++owner.current;
		setLoading(true);
		setCopying(false);
		setError("");
		setFeedback("");
		setRecipe(null);
		void api<Recipe>(`/api/sandboxes/${encodeURIComponent(name)}/cli-recipe`, {
			instance,
		})
			.then((value) => {
				if (owner.current !== key) return;
				if (value.name !== name || value.instance !== instance)
					throw new Error(
						"These commands belong to another sandbox instance. Reopen the saved sandbox.",
					);
				setRecipe(value);
			})
			.catch((reason) => {
				if (owner.current === key) setError(String(reason));
			})
			.finally(() => {
				if (owner.current === key) setLoading(false);
			});
	}, [name, instance]);
	useEffect(() => {
		read();
		return () => {
			++owner.current;
		};
	}, [read]);
	async function copy() {
		if (!recipe || copying) return;
		const key = owner.current;
		setCopying(true);
		setFeedback("");
		try {
			await navigator.clipboard.writeText(recipe.commands);
			if (owner.current === key) setFeedback("Commands copied.");
		} catch {
			if (owner.current === key)
				setFeedback(
					"Clipboard access was unavailable. Select the commands and copy them manually.",
				);
		} finally {
			if (owner.current === key) setCopying(false);
		}
	}
	return (
		<div className="lifecycle-detail">
			<button type="button" className="breadcrumb" onClick={onBack}>
				<ArrowLeft size={18} />
				Sandboxes
			</button>
			<h1>CLI commands for {name}</h1>
			{loading && (
				<p role="status">
					<LoaderCircle className="spin" size={18} aria-hidden="true" /> Reading
					saved settings…
				</p>
			)}
			{error && (
				<div role="alert" className="error">
					<p>{error}</p>
					<button type="button" onClick={read}>
						Read commands again
					</button>
				</div>
			)}
			{recipe && (
				<section className="settings-panel form-section">
					<h2>{recipe.title}</h2>
					{recipe.notes.map((note) => (
						<p key={note}>{note}</p>
					))}
					<textarea
						aria-label="CLI commands"
						rows={12}
						readOnly
						value={recipe.commands}
						spellCheck={false}
					/>
					<button type="button" disabled={copying} onClick={() => void copy()}>
						{copying ? "Copying…" : "Copy commands"}
					</button>
					{feedback && <p role="status">{feedback}</p>}
				</section>
			)}
		</div>
	);
}
