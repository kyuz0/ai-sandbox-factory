import { ChevronDown } from "lucide-react";
import {
	Fragment,
	type ReactNode,
	useEffect,
	useId,
	useRef,
	useState,
} from "react";
import { api } from "./api";
import { CollectionTable } from "./CollectionTable";
import { DirectoryPicker } from "./DirectoryPicker";
import { EmbeddingModels } from "./EmbeddingModels";
import { FolderGrants } from "./FolderGrants";
import {
	editable,
	equal,
	flatten,
	folderRows,
	selectedMembers,
	settingsRows,
} from "./forms";
import { GPUChoices } from "./GPUChoices";
import { ModelDiscovery } from "./ModelDiscovery";
import { NetworkComparison, networkDescription } from "./NetworkComparison";
import { ScratchFields } from "./ScratchFields";
import { SettingRows } from "./SettingRows";
import { SpeechModels } from "./SpeechModels";
import { MicrophoneTest, SpeechOutput } from "./SpeechOutput";
import type { Control, Field, ScratchPolicy, Value, Values } from "./types";

function MultiField({
	field,
	value,
	onChange,
}: {
	field: Field;
	value: string[];
	onChange: (value: Value) => void;
}) {
	const [filter, setFilter] = useState("");
	const choices = field.choices || [];
	const groups = field.groups?.length
		? field.groups
		: [
				{
					id: "all",
					label: field.label,
					values: choices.map(([, key]) => key),
				},
			];
	const query = filter.trim().toLocaleLowerCase();
	const visible = choices.filter(([label]) =>
		label.toLocaleLowerCase().includes(query),
	);
	return (
		<fieldset className="multi-field">
			<legend>{field.label}</legend>
			{choices.length > 8 ? (
				<input
					aria-label={`Search ${field.label}`}
					placeholder={`Search ${field.label.toLowerCase()}…`}
					value={filter}
					onChange={(event) => setFilter(event.target.value)}
				/>
			) : null}
			<p className="field-help" role="status">
				{value.length} selected{query && ` · ${visible.length} shown`}
			</p>
			{groups.map((group) => {
				const members = visible.filter(([, key]) => group.values.includes(key));
				if (!members.length) return null;
				const shown = members.map(([, key]) => key);
				const checked = shown.filter((key) => value.includes(key)).length;
				const selected = group.values.filter((key) =>
					value.includes(key),
				).length;
				return (
					<div className="choice-group" key={group.id}>
						<details>
							<summary>
								<ChevronDown size={18} />
								<span>
									{group.label}
									<small>
										{selected} of {group.values.length} selected
									</small>
								</span>
							</summary>
							{field.key === "website_groups" && group.id === "ut1" ? (
								<div
									className="field-help curlie-credit"
									title="Curlie Directory Attribution"
								>
									With content from{" "}
									<a
										href="https://curlie.org/"
										target="_blank"
										rel="noopener noreferrer"
										title="Curlie - the largest human-edited directory of the web"
									>
										Curlie.org
									</a>{" "}
									- the largest human-edited directory of the web. Contribute by
									submitting a website or becoming an editor. Adapted hostname
									lists ·{" "}
									<a
										href="https://creativecommons.org/licenses/by/3.0/"
										target="_blank"
										rel="noopener noreferrer"
									>
										CC BY 3.0
									</a>
								</div>
							) : null}
							<fieldset className="group-actions" aria-label={group.label}>
								<button
									type="button"
									className="text-button"
									disabled={checked === shown.length}
									onClick={() => onChange(selectedMembers(value, shown, true))}
								>
									{query ? "Select shown" : "Select all"}
								</button>
								<button
									type="button"
									className="text-button"
									disabled={!checked}
									onClick={() => onChange(selectedMembers(value, shown, false))}
								>
									{query ? "Clear shown" : "Clear all"}
								</button>
							</fieldset>
							<div className="group-options">
								{members.map(([label, key]) => (
									<label className="check-choice" key={key}>
										<input
											type="checkbox"
											checked={value.includes(key)}
											onChange={(event) =>
												onChange(
													selectedMembers(value, [key], event.target.checked),
												)
											}
										/>
										<span>{label}</span>
									</label>
								))}
							</div>
						</details>
					</div>
				);
			})}
			{!visible.length ? (
				<p>No matching choices. Your selections are kept.</p>
			) : null}
		</fieldset>
	);
}

function SearchOrder({
	field,
	providers,
	values,
	onChange,
}: {
	field: Field;
	providers: [string, string][];
	values: Values;
	onChange: (mode: string) => void;
}) {
	const requested = String(values.search_mode).split(",");
	const order = requested.filter((id) =>
		providers.some(([, name]) => id === name),
	);
	const automatic = requested[0] === "auto";
	const primary: [string, string][] = [
		["Automatic fallback", "auto"],
		...providers.map(([name, id]): [string, string] => [
			order.length < 2 ? `Only ${name}` : name,
			id,
		]),
	];
	if (!automatic && !order.length) primary.unshift(["Choose a provider", ""]);
	function change(position: number, id: string) {
		if (id === "auto") return onChange(id);
		const next = order.slice();
		if (!id) next.splice(position);
		else {
			const old = next.indexOf(id);
			if (old !== -1) next[old] = next[position];
			next[position] = id;
		}
		if (next.length) onChange(next.join(","));
	}
	return (
		<>
			<FieldInput
				field={{ ...field, choices: primary }}
				value={automatic ? "auto" : (order[0] ?? "")}
				values={values}
				onChange={(value) => change(0, String(value))}
			/>
			{order
				.slice(0, Math.max(0, providers.length - 1))
				.map((previous, index) => {
					const position = index + 1;
					const choices = providers.filter(
						([, id]) => !order.slice(0, position).includes(id),
					);
					return (
						<FieldInput
							key={previous}
							field={{
								...field,
								key: `fallback-${position}`,
								label:
									position === 1 ? "If search fails" : `Fallback ${position}`,
								choices: [["No fallback", ""], ...choices],
							}}
							value={order[position] ?? ""}
							values={values}
							onChange={(value) => change(position, String(value))}
						/>
					);
				})}
		</>
	);
}

function FieldInput({
	field,
	value,
	values,
	onChange,
}: {
	field: Field;
	value: Value;
	values: Values;
	onChange: (value: Value) => void;
}) {
	const id = useId();
	const [browsing, setBrowsing] = useState(false);
	if (field.key === "network")
		field = { ...field, help: networkDescription(value) };
	if (
		field.visible_when &&
		Object.entries(field.visible_when).some(
			([key, expected]) => values[key] !== expected,
		)
	)
		return null;
	if (!editable(field) && !(field.type === "password" && field.secret))
		return (
			<p className="field-help">
				{field.label}: configure credentials in the terminal manager.
			</p>
		);
	const disabled = Boolean(field.depends && !values[field.depends]);
	if (field.type === "rows" && field.row_kind === "folders")
		return (
			<fieldset
				className="field"
				data-field={field.key}
				data-field-type={field.type}
				aria-describedby={field.help ? `${id}-help` : undefined}
			>
				<legend>{field.label}</legend>
				<FolderGrants
					rows={folderRows(value) ? value : []}
					onChange={onChange}
				/>
				{field.help ? (
					<p className="field-help" id={`${id}-help`}>
						{field.help}
					</p>
				) : null}
			</fieldset>
		);
	if (field.type === "rows" && field.columns?.length)
		return (
			<fieldset
				className="field"
				data-field={field.key}
				data-field-type={field.type}
				aria-describedby={field.help ? `${id}-help` : undefined}
			>
				<legend>{field.label}</legend>
				<SettingRows
					field={field}
					rows={settingsRows(value) ? value : []}
					onChange={onChange}
				/>
				{field.help ? (
					<p className="field-help" id={`${id}-help`}>
						{field.help}
					</p>
				) : null}
			</fieldset>
		);
	if (field.type === "multi" && field.key === "gpus")
		return (
			<GPUChoices
				field={field}
				value={Array.isArray(value) ? (value as string[]) : []}
				onChange={onChange}
			/>
		);
	if (field.type === "multi")
		return (
			<MultiField
				field={field}
				value={
					Array.isArray(value) &&
					value.every((item) => typeof item === "string")
						? (value as string[])
						: []
				}
				onChange={onChange}
			/>
		);
	return (
		<div
			className={`field ${disabled ? "field-disabled" : ""}`}
			data-field={field.key}
			data-field-type={field.type}
		>
			{field.type === "checkbox" ? (
				<label className="toggle-label" htmlFor={id}>
					<input
						id={id}
						aria-describedby={field.help ? `${id}-help` : undefined}
						type="checkbox"
						role="switch"
						aria-checked={Boolean(value)}
						checked={Boolean(value)}
						disabled={disabled}
						onChange={(event) => onChange(event.target.checked)}
					/>
					<span>{field.label}</span>
				</label>
			) : (
				<>
					<label htmlFor={id}>{field.label}</label>
					{field.type === "select" ? (
						<select
							id={id}
							aria-describedby={field.help ? `${id}-help` : undefined}
							value={String(value)}
							disabled={disabled}
							onChange={(event) => onChange(event.target.value)}
						>
							{!(field.choices || []).some(
								([, key]) => key === String(value),
							) ? (
								<option value={String(value)}>Saved choice unavailable</option>
							) : null}
							{(field.choices || []).map(([label, key]) => (
								<option key={key} value={key}>
									{label}
								</option>
							))}
						</select>
					) : field.type === "textarea" ? (
						<textarea
							id={id}
							aria-describedby={field.help ? `${id}-help` : undefined}
							value={String(value)}
							disabled={disabled}
							rows={3}
							onChange={(event) => onChange(event.target.value)}
						/>
					) : (
						<input
							id={id}
							aria-describedby={field.help ? `${id}-help` : undefined}
							type={field.type === "password" ? "password" : "text"}
							autoComplete={
								field.type === "password" ? "new-password" : undefined
							}
							value={String(value)}
							disabled={disabled}
							onChange={(event) => onChange(event.target.value)}
						/>
					)}
				</>
			)}
			{field.help ? (
				<p className="field-help" id={`${id}-help`}>
					{field.help}
				</p>
			) : null}
			{field.key === "network" && <NetworkComparison />}
			{field.browse ? (
				<button
					type="button"
					className="text-button"
					aria-label={`Browse for ${field.label}`}
					disabled={disabled}
					onClick={() => setBrowsing(true)}
				>
					Browse {field.browse.mode === "file" ? "file" : "folder"}…
				</button>
			) : null}
			{browsing ? (
				<DirectoryPicker
					initial={String(value)}
					within={field.browse?.within}
					mode={field.browse?.mode}
					onCancel={() => setBrowsing(false)}
					onSelect={(selected) => {
						onChange(selected);
						setBrowsing(false);
					}}
				/>
			) : null}
		</div>
	);
}

function FieldGroup({
	group,
	children,
	changed = false,
}: {
	changed?: boolean;
	group: NonNullable<Control["groups"]>[number];
	children: ReactNode;
}) {
	const [open, setOpen] = useState(group.collapsed === false || changed);
	return (
		<details
			className="expand-group"
			open={open}
			onToggle={(event) => setOpen(event.currentTarget.open)}
		>
			<summary>
				<ChevronDown size={18} />
				{group.label}
			</summary>
			<div className="accordion-body">{children}</div>
		</details>
	);
}

export function ControlFields({
	control,
	sandbox,
	onScratch,
	edits,
	onChange,
	showHeading = true,
}: {
	control: Control;
	sandbox?: { name: string; instance: string };
	onScratch?: () => void;
	edits: Record<string, Values>;
	onChange: (section: string, key: string, value: Value) => void;
	showHeading?: boolean;
}) {
	const searchProviders =
		control.id === "web-search"
			? flatten(control.children || [])
					.filter(
						(child) =>
							child.id.startsWith("search-provider:") &&
							(edits[child.id]?.included ?? !child.action),
					)
					.map(
						(child) =>
							[child.label, child.id.slice("search-provider:".length)] as [
								string,
								string,
							],
					)
			: [];
	const values: Values = Object.fromEntries(
		control.fields.map((field) => [
			field.key,
			edits[control.id]?.[field.key] ?? field.value,
		]),
	);
	function changeSearchProvider(section: string, key: string, value: Value) {
		onChange(section, key, value);
		if (key !== "included" || value !== false) return;
		const order = String(values.search_mode).split(",");
		const id = section.slice("search-provider:".length);
		if (!order.includes(id)) return;
		const remaining = order.filter((name) => name !== id);
		if (!remaining.length) onChange("web-search", "enabled", false);
		onChange("web-search", "search_mode", remaining.join(",") || "auto");
	}
	const grouped = new Set(
		control.fields.filter((field) => field.group).map((field) => field.group),
	);
	const [choosingProvider, setChoosingProvider] = useState(false);
	const providerPicker = useRef<HTMLDivElement>(null);
	const providerChooser = useRef<HTMLElement>(null);
	const providerAdd = useRef<HTMLButtonElement>(null);
	const providerChooserId = useId();
	const [providerFocus, setProviderFocus] = useState("");
	const [editingProvider, setEditingProvider] = useState("");
	const [editingConnector, setEditingConnector] = useState("");
	const connectorTrigger = useRef<HTMLButtonElement | null>(null);
	useEffect(() => {
		if (choosingProvider)
			providerChooser.current
				?.querySelector<HTMLInputElement>('input[type="search"]')
				?.focus();
	}, [choosingProvider]);
	useEffect(() => {
		const current = control.children?.find(
			(child) => child.id === editingProvider,
		);
		if (
			current &&
			!(
				edits[current.id]?.enabled ??
				current.fields.find((field) => field.key === "enabled")?.value
			)
		) {
			setEditingProvider("");
			providerAdd.current?.focus();
		}
	}, [control.children, edits, editingProvider]);
	useEffect(() => {
		if (!providerFocus) return;
		const target = Array.from(
			providerPicker.current?.querySelectorAll<HTMLElement>("[data-control]") ||
				[],
		).find((element) => element.dataset.control === providerFocus);
		if (target) {
			Array.from(
				target.querySelectorAll<HTMLElement>(
					"input, select, textarea, button, summary",
				),
			)
				.find(
					(element) =>
						element.getClientRects().length > 0 &&
						!element.matches(":disabled"),
				)
				?.focus();
			setProviderFocus("");
		}
	}, [providerFocus]);
	const visibleFields = (items: Field[]) =>
		items.filter((field) => {
			if (
				(control.id.startsWith("hosted:") ||
					control.id.startsWith("local-key:") ||
					control.id.startsWith("model-provider:")) &&
				(field.key === "credential" || field.key === "replace") &&
				field.choices?.length === 1 &&
				values[field.key] === field.value
			)
				return false;
			if (
				field.key === "website_groups" &&
				(values.network === "unrestricted" || values.network === "public-web")
			)
				return false;
			if (
				control.id.startsWith("search-provider:") &&
				values.included === false &&
				field.key !== "included"
			)
				return false;
			let dependency = field.depends;
			const visited = new Set<string>();
			while (dependency) {
				if (!values[dependency] || visited.has(dependency)) return false;
				visited.add(dependency);
				dependency = control.fields.find(
					(item) => item.key === dependency,
				)?.depends;
			}
			return true;
		});
	const renderInput = (field: Field) =>
		field.type === "scratch_vm" ? (
			<ScratchFields
				hint={field.help}
				provisioned={field.provisioned}
				value={values[field.key] as ScratchPolicy}
				onChange={(v) => onChange(control.id, field.key, v)}
				dirty={!equal(values[field.key], field.value)}
				onManage={onScratch}
			/>
		) : field.key === "search_mode" ? (
			<SearchOrder
				field={field}
				providers={searchProviders}
				values={values}
				onChange={(value) => onChange(control.id, field.key, value)}
			/>
		) : (
			<FieldInput
				field={field}
				value={values[field.key]}
				values={values}
				onChange={(value) => onChange(control.id, field.key, value)}
			/>
		);
	const renderField = (field: Field) => (
		<Fragment key={field.key}>
			{renderInput(field)}
			{field.key === "prompt_choice" &&
			control.prompt_previews &&
			(values.prompt_choice ?? field.value) !== "custom" ? (
				control.prompt_previews[String(values.prompt_choice ?? field.value)] ? (
					<div className="prompt-preview">
						<h4>
							Selected instructions ·{" "}
							{
								control.prompt_previews[
									String(values.prompt_choice ?? field.value)
								].name
							}
						</h4>
						<pre className="worker-diagnostic">
							{
								control.prompt_previews[
									String(values.prompt_choice ?? field.value)
								].text
							}
						</pre>
					</div>
				) : (values.prompt_choice ?? field.value) === "none" ? (
					<p className="field-help">
						The agent keeps its usual instructions. Your custom draft is
						retained for later.
					</p>
				) : (
					<p className="notice">
						This saved add-on choice changed or was removed. Choose its current
						entry or use Custom instructions; your draft is kept.
					</p>
				)
			) : null}
		</Fragment>
	);
	const renderFields = (items: Field[]) =>
		visibleFields(items).map(renderField);
	// Preserve the schema's order within each group. Keep the switch mounted
	// when its dependent fields appear, including switches nested under Slack.
	const relatedFields = (items: Field[]): ReactNode => {
		const parents = new Set(
			items.filter((f) => f.type === "checkbox").map((f) => f.key),
		);
		const renderLevel = (parent?: string): ReactNode =>
			visibleFields(
				items.filter(
					(f) =>
						(f.depends && parents.has(f.depends) ? f.depends : undefined) ===
						parent,
				),
			).map((field) => {
				if (
					!parents.has(field.key) ||
					!items.some((f) => f.depends === field.key)
				)
					return renderField(field);
				return (
					<div className="dependent-setting" key={field.key}>
						{renderInput(field)}
						{values[field.key] ? (
							<div className="related-fields">{renderLevel(field.key)}</div>
						) : null}
					</div>
				);
			});
		return renderLevel();
	};
	const fields = (items: Field[]) => {
		if (items.some((field) => field.key === "knowledge_embedding")) {
			const model = items.find(
				(field) => field.key === "knowledge_embedding_model",
			);
			const canFind = control.embedding_providers?.includes(
				String(values.knowledge_embedding_provider),
			);
			return (
				<>
					{renderFields(
						items.filter((f) => !f.key.startsWith("knowledge_embedding_")),
					)}
					{values.knowledge_embedding === "endpoint" ? (
						<div className="embedding-settings">
							{renderFields(
								items.filter(
									(f) =>
										f.key.startsWith("knowledge_embedding_") && f !== model,
								),
							)}
							{model && sandbox && canFind ? (
								<EmbeddingModels
									values={values}
									name={sandbox.name}
									instance={sandbox.instance}
									onSelect={(id) => onChange(control.id, model.key, id)}
								>
									{renderInput({ ...model, help: "" })}
								</EmbeddingModels>
							) : (
								model && renderInput(model)
							)}
						</div>
					) : null}
				</>
			);
		}
		if (items.some((field) => field.key === "image_generation")) {
			const port = String(values.image_port || "").trim();
			return (
				<>
					{renderFields(
						items.filter((field) => field.key === "image_generation"),
					)}
					{values.image_generation ? (
						<div className="voice-settings">
							{renderFields(
								items.filter((field) => field.key === "image_port"),
							)}
							<ModelDiscovery
								kind="image"
								scopeKey={port}
								selected={values.image_model}
								disabled={!port}
								help="Find models on the local server or enter a model ID."
								discover={() =>
									api<{ models: string[] }>("/api/images/catalogue", { port })
								}
								onSelect={(id) => onChange(control.id, "image_model", id)}
							>
								{renderFields(
									items.filter((field) => field.key === "image_model"),
								)}
							</ModelDiscovery>
						</div>
					) : null}
				</>
			);
		}
		if (items.some((field) => field.key === "voice_output")) {
			return (
				<>
					{renderFields(items.filter((field) => field.key === "voice_output"))}
					{values.voice_output ? (
						<SpeechOutput
							values={values}
							render={(...keys) =>
								renderFields(items.filter((field) => keys.includes(field.key)))
							}
							change={(key, id) => onChange(control.id, key, id)}
						/>
					) : null}
				</>
			);
		}
		if (!items.some((field) => field.key === "voice_input"))
			return relatedFields(items);
		const speech = items.filter((field) => field.depends === "voice_input");
		return (
			<>
				{renderFields(items.filter((field) => field.depends !== "voice_input"))}
				{values.voice_input ? (
					<div className="voice-settings">
						<div className="speech-endpoint">
							{renderFields(
								speech.filter(
									(field) =>
										field.key !== "voice_input_model" &&
										field.key !== "voice_input_language",
								),
							)}
						</div>
						<SpeechModels
							values={values}
							onSelect={(id) => onChange(control.id, "voice_input_model", id)}
						>
							{renderFields(
								speech.filter((field) => field.key === "voice_input_model"),
							)}
						</SpeechModels>
						{renderFields(
							speech.filter((field) => field.key === "voice_input_language"),
						)}
						{items.some((f) => f.key === "voice_input" && f.microphone_test) ? (
							<MicrophoneTest />
						) : null}
					</div>
				) : null}
			</>
		);
	};
	if (
		control.id === "advisors" &&
		!sandbox &&
		control.fields.some((f) => f.key.startsWith("copy_"))
	) {
		return (
			<div className="advisor-choices" data-control={control.id}>
				<p>
					Choose who Pi can consult. You can sign in after setup or copy a
					sign-in now.
				</p>
				{control.fields
					.filter((f) => !f.depends)
					.map((advisor) => (
						<fieldset
							className="advisor-choice"
							key={advisor.key}
							aria-label={advisor.label}
						>
							{fields([advisor])}
							{values[advisor.key] &&
							control.fields.some((f) => f.depends === advisor.key) ? (
								<div className="advisor-signin">
									{fields(
										control.fields.filter((f) => f.depends === advisor.key),
									)}
								</div>
							) : null}
						</fieldset>
					))}
			</div>
		);
	}
	if (
		control.action === "choose-creation-provider" ||
		control.id === "provider-plugins"
	) {
		const children = control.children || [];
		const selected = children.find((child) => child.id === editingProvider);
		const enabled = (child: Control) =>
			Boolean(
				edits[child.id]?.enabled ??
					child.fields.find((field) => field.key === "enabled")?.value,
			);
		const configured = children.filter(enabled);
		const available = children.filter((child) => !enabled(child));
		const hosted = control.id === "hosted-providers";
		const availableLabel = hosted ? "hosted providers" : "provider plugins";
		const columnLabels = {
			name: "Provider",
			description: "Connection",
			version: "Status",
		};
		const rows = (items: Control[]) =>
			items.map((child) => {
				const active = enabled(child);
				const action = active ? "Edit" : "Add";
				return {
					id: child.id,
					name: child.label,
					description: child.description || "",
					version: active ? "Enabled" : "Off",
					details: [
						["Provider", child.label],
						["Connection", child.description || "—"],
						["Status", active ? "Enabled" : "Off"],
					] as [string, string][],
					actions: (
						<button
							type="button"
							aria-label={`${action} ${child.label}`}
							onClick={() => {
								if (!active) onChange(child.id, "enabled", true);
								setEditingProvider(child.id);
								setProviderFocus(child.id);
								setChoosingProvider(false);
							}}
						>
							{action}
						</button>
					),
				};
			});
		return (
			<section
				aria-label={control.label}
				className="form-section creation-provider-list"
				ref={providerPicker}
			>
				{showHeading && <h3>{hosted ? "Hosted providers" : control.label}</h3>}
				{configured.length ? (
					<CollectionTable
						label={
							hosted
								? "configured hosted providers"
								: "configured provider plugins"
						}
						keepVersionOnNarrow
						columnLabels={columnLabels}
						rows={rows(configured)}
					/>
				) : (
					<p className="quiet">
						{hosted
							? "Connect an account such as OpenAI, Anthropic or OpenRouter."
							: "Use a provider plugin installed from the Library."}
					</p>
				)}
				{selected && enabled(selected) && (
					<ControlFields control={selected} edits={edits} onChange={onChange} />
				)}
				<button
					ref={providerAdd}
					type="button"
					disabled={!available.length}
					aria-expanded={choosingProvider}
					aria-controls={
						choosingProvider && available.length ? providerChooserId : undefined
					}
					onClick={() => setChoosingProvider((current) => !current)}
				>
					{hosted ? "Add hosted provider…" : "Add provider plugin…"}
				</button>
				{choosingProvider && available.length > 0 && (
					<section
						id={providerChooserId}
						ref={providerChooser}
						className="form-section"
						aria-label={availableLabel}
					>
						<CollectionTable
							label={availableLabel}
							keepVersionOnNarrow
							columnLabels={columnLabels}
							rows={rows(available)}
						/>
					</section>
				)}
			</section>
		);
	}
	if (control.id === "connectors") {
		const children = control.children || [];
		const selected = children.find((child) => child.id === editingConnector);
		return (
			<section
				className="form-section"
				data-control={control.id}
				aria-label={control.label}
				ref={providerPicker}
			>
				{showHeading ? <h3>{control.label}</h3> : null}
				<CollectionTable
					label={control.label}
					keepVersionOnNarrow
					columnLabels={{
						name: "Connector",
						description: "Description",
						version: "Saved status",
					}}
					rows={children.map((child) => ({
						id: child.id,
						name: child.label,
						description: child.description || "",
						version: child.status || "—",
						details: [
							["Connector", child.label],
							["Status", child.status || "—"],
							["Description", child.description || "—"],
						],
						actions: (
							<button
								type="button"
								className="text-button"
								aria-label={`Configure ${child.label}`}
								onClick={(event) => {
									connectorTrigger.current = event.currentTarget;
									setEditingConnector(child.id);
									setProviderFocus(child.id);
								}}
							>
								Configure
							</button>
						),
					}))}
				/>
				{selected && (
					<div className="form-section">
						<button
							type="button"
							onClick={() => {
								setEditingConnector("");
								(connectorTrigger.current?.isConnected
									? connectorTrigger.current
									: providerPicker.current?.querySelector<HTMLInputElement>(
											'input[type="search"]',
										)
								)?.focus();
							}}
						>
							Hide {selected.label} settings
						</button>
						<ControlFields
							control={selected}
							edits={edits}
							onChange={onChange}
						/>
					</div>
				)}
			</section>
		);
	}
	if (control.id === "search-add")
		return (
			<div className="provider-picker" ref={providerPicker}>
				{(control.children || [])
					.filter((child) => edits[child.id]?.included === true)
					.map((child) => (
						<ControlFields
							key={child.id}
							control={{ ...child, action: undefined }}
							edits={edits}
							onChange={onChange}
						/>
					))}
				<button
					type="button"
					disabled={(control.children || []).every(
						(child) => edits[child.id]?.included === true,
					)}
					aria-expanded={choosingProvider}
					onClick={() => setChoosingProvider((current) => !current)}
				>
					Add provider…
				</button>
				{choosingProvider ? (
					<fieldset
						className="provider-choices"
						aria-label="Available search providers"
					>
						{(control.children || [])
							.filter((child) => edits[child.id]?.included !== true)
							.map((child) => (
								<button
									type="button"
									key={child.id}
									onClick={() => {
										setProviderFocus(child.id);
										onChange(child.id, "included", true);
										setChoosingProvider(false);
									}}
								>
									Add {child.label}
								</button>
							))}
					</fieldset>
				) : null}
			</div>
		);
	return (
		<section
			className={showHeading ? "form-section control-fields" : "control-fields"}
			data-control={control.id}
			aria-label={control.label}
		>
			{showHeading &&
			control.id !== "gpu-access" &&
			control.id !== "scratch-vm" &&
			control.id !== "network" ? (
				control.id.startsWith("hosted:") ||
				control.id.startsWith("model-provider:") ? (
					<h4>{control.label}</h4>
				) : (
					<h3>{control.label}</h3>
				)
			) : null}
			{control.description ? (
				<p className="field-help">{control.description}</p>
			) : null}
			{control.id === "profile" && control.action ? (
				<>
					{control.profile_name ? <p>{control.profile_name}</p> : null}
					{control.folder ? (
						<p className="worker-diagnostic">
							Editable folder · {control.folder}
						</p>
					) : null}
					<details className="explanation">
						<summary>Applied profile details</summary>
						<dl className="worker-diagnostic">
							{control.facts
								?.filter((fact) => fact.value)
								.map((fact) => (
									<Fragment key={fact.label}>
										<dt>{fact.label}</dt>
										<dd>{fact.value}</dd>
									</Fragment>
								))}
							{control.services?.length ? (
								<>
									<dt>Services</dt>
									<dd>{control.services.join(", ")}</dd>
								</>
							) : null}
						</dl>
					</details>
					<button
						type="button"
						aria-pressed={Boolean(edits.profile?.operation)}
						onClick={() =>
							onChange(
								"profile",
								"operation",
								edits.profile?.operation ? "" : control.action || "",
							)
						}
					>
						{edits.profile?.operation
							? "Remove profile from review"
							: control.action_label}
					</button>
					{edits.profile?.operation === control.action ? (
						<>
							{fields(control.fields)}
							<p className="field-help">Included in Review all changes.</p>
						</>
					) : null}
				</>
			) : control.action ? (
				<p className="notice">
					Could not load {control.label}. Reload Settings to try again.
				</p>
			) : (
				<>
					{fields(control.fields.filter((field) => !field.group))}
					{(control.groups || [])
						.filter(
							(group) =>
								grouped.has(group.id) &&
								visibleFields(
									control.fields.filter((field) => field.group === group.id),
								).length > 0,
						)
						.map((group) => (
							<FieldGroup
								group={
									group.id === "image-generation"
										? {
												...group,
												label: `${group.label} · ${values.image_generation ? "On" : "Off"}`,
											}
										: group.id === "gpu-access"
											? {
													...group,
													label: `GPU access · ${Array.isArray(values.gpus) && values.gpus.length ? `${values.gpus.length} selected` : "Off"}`,
												}
											: group
								}
								key={group.id}
								changed={control.fields.some(
									(field) =>
										field.group === group.id &&
										!equal(values[field.key], field.value),
								)}
							>
								{fields(
									control.fields.filter((field) => field.group === group.id),
								)}
							</FieldGroup>
						))}
				</>
			)}
			{(control.id !== "web-search" || values.enabled) &&
				(control.children || [])
					.filter((child) => child.action !== "discover-skills")
					.map((child) => (
						<ControlFields
							key={child.id}
							control={child}
							edits={edits}
							onChange={
								control.id === "web-search" ? changeSearchProvider : onChange
							}
						/>
					))}
			{control.help ? (
				<details className="explanation">
					<summary>About {control.label}</summary>
					<p>{control.help}</p>
				</details>
			) : null}
		</section>
	);
}
