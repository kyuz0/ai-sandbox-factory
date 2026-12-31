import { ChevronDown } from "lucide-react";
import { useId, useRef } from "react";
import type { ScratchPolicy } from "./types";
import "./Scratch.css";

const actions = ["create", "start", "stop", "reset", "delete"];
const title = (action: string) =>
	action.charAt(0).toUpperCase() + action.slice(1);
export const permitted = (allow: string[], autoNetwork = false) =>
	allow.length === 0
		? autoNetwork
			? "Ask except for network changes"
			: "Ask each time"
		: allow.length === actions.length
			? "All five actions allowed"
			: `Allow ${allow.map(title).join(", ")}`;
export const limits = (
	value: Pick<ScratchPolicy, "cpus" | "memory_gib" | "disk_gib">,
) =>
	`${value.cpus || "–"} vCPU · ${value.memory_gib || "–"} GiB RAM · ${value.disk_gib || "–"} GiB disk`;
export const network = (value: Pick<ScratchPolicy, "internet" | "ports">) => {
	const ports = Array.isArray(value.ports)
		? value.ports.join(", ")
		: value.ports.trim();
	const web = value.internet
		? "Internet follows sandbox rules"
		: "Internet off";
	return ports ? `${web} · The VM can connect to sandbox ports ${ports}` : web;
};

export type ScratchSize = Pick<
	ScratchPolicy,
	"cpus" | "memory_gib" | "disk_gib"
>;

export function SizeFields({
	value,
	set,
}: {
	value: ScratchSize;
	set: (v: Partial<ScratchSize>) => void;
}) {
	return (
		<div className="scratch-limits">
			{(
				[
					["cpus", "vCPUs"],
					["memory_gib", "RAM (GiB)"],
					["disk_gib", "Disk (GiB)"],
				] as const
			).map(([field, label]) => (
				<label key={field} className="field">
					<span>{label}</span>
					<input
						inputMode="numeric"
						value={value[field]}
						maxLength={9}
						onChange={({ target }) => {
							if (/^\d*$/.test(target.value)) set({ [field]: target.value });
						}}
					/>
				</label>
			))}
		</div>
	);
}

export type ScratchNetwork = Pick<ScratchPolicy, "internet" | "ports">;
export function NetworkFields({
	value,
	set,
	policy,
}: {
	value: ScratchNetwork;
	set: (v: Partial<ScratchNetwork>) => void;
	policy?: ScratchNetwork;
}) {
	const id = useId();
	return (
		<>
			<label className="field">
				<span>Internet access</span>
				<select
					disabled={policy?.internet === false}
					value={value.internet ? "gateway" : "off"}
					onChange={({ target }) =>
						set({ internet: target.value === "gateway" })
					}
				>
					<option value="gateway">Use sandbox web rules</option>
					<option value="off">Off</option>
				</select>
			</label>
			{(!policy || policy.ports.length > 0) && (
				<label className="field">
					<span>Workspace ports</span>
					<input
						value={
							Array.isArray(value.ports) ? value.ports.join(", ") : value.ports
						}
						placeholder="e.g. 3000, 5432"
						aria-describedby={`${id}-ports`}
						onChange={({ target }) => {
							if (/^[0-9, ]*$/.test(target.value)) set({ ports: target.value });
						}}
					/>
					<span id={`${id}-ports`} className="field-help">
						{policy
							? `Allowed ports · ${policy.ports.toString().replaceAll(",", ", ")}`
							: "Enter the ports the VM can connect to in the sandbox."}
					</span>
				</label>
			)}
		</>
	);
}

export function ScratchFields({
	hint,
	value,
	provisioned,
	dirty,
	onChange,
	onManage,
}: {
	value: ScratchPolicy;
	hint?: string;
	provisioned?: boolean;
	dirty: boolean;
	onChange: (value: ScratchPolicy) => void;
	onManage?: () => void;
}) {
	const id = useId();
	const { allow } = value;
	const previous = useRef(actions);
	const set = (changes: Partial<ScratchPolicy>) =>
		onChange({ ...value, ...changes });
	const choose = (selected: string[]) => {
		if (allow.length && !selected.length) previous.current = allow;
		set({ allow: selected });
	};
	return (
		<details className="expand-group scratch-options" data-field="scratch_vm">
			<summary>
				<ChevronDown size={18} />
				Scratch VM
				<span>
					{value.enabled ? permitted(allow, value.auto_network) : "Off"}
				</span>
			</summary>
			<div className="accordion-body">
				<label className="scratch-toggle toggle-label">
					<input
						type="checkbox"
						role="switch"
						checked={value.enabled}
						aria-checked={value.enabled}
						disabled={provisioned}
						onChange={(e) => set({ enabled: e.target.checked })}
					/>
					<span>Enable Scratch VM</span>
				</label>
				{hint && <p className="field-help">{hint}</p>}
				{provisioned && (
					<p className="field-help">
						Delete the VM before turning off Scratch.
					</p>
				)}
				{value.enabled && (
					<>
						<label className="scratch-toggle toggle-label">
							<input
								type="checkbox"
								role="switch"
								aria-checked={allow.length > 0}
								checked={allow.length > 0}
								onChange={({ target }) =>
									choose(target.checked ? previous.current : [])
								}
							/>
							<span>Let the agent act without asking</span>
						</label>
						{allow.includes("reset") || allow.includes("delete") ? (
							<p className="scratch-warning">
								The agent can erase the VM disk without asking.
							</p>
						) : null}
						<details className="expand-group">
							<summary>
								<ChevronDown size={18} />
								Choose actions<span>{allow.length} of 5 allowed</span>
							</summary>
							<div className="accordion-body">
								<div className="group-actions">
									<button type="button" onClick={() => choose(actions)}>
										Allow all
									</button>
									<button type="button" onClick={() => choose([])}>
										Ask for all
									</button>
								</div>
								<table
									className="scratch-actions"
									aria-label="Agent permissions"
								>
									<thead>
										<tr>
											<th scope="col">Action</th>
											<th scope="col">Allow</th>
											<th scope="col">Ask first</th>
										</tr>
									</thead>
									<tbody>
										{actions.map((action) => (
											<tr key={action}>
												<th scope="row">{title(action)}</th>
												{[true, false].map((grant) => (
													<td key={String(grant)}>
														<label>
															<input
																type="radio"
																name={`${id}-${action}`}
																aria-label={`${title(action)} · ${grant ? "Allow" : "Ask first"}`}
																checked={allow.includes(action) === grant}
																onChange={() =>
																	choose(
																		actions.filter((item) =>
																			item === action
																				? grant
																				: allow.includes(item),
																		),
																	)
																}
															/>
														</label>
													</td>
												))}
											</tr>
										))}
									</tbody>
								</table>
							</div>
						</details>
						<details className="expand-group">
							<summary>
								<ChevronDown size={18} />
								VM limits<span>{limits(value)}</span>
							</summary>
							<div className="accordion-body">
								{provisioned ? (
									<p className="field-help">Stop the VM to resize it.</p>
								) : (
									<>
										<SizeFields value={value} set={set} />
										<p className="field-help">
											Minimum 1 vCPU, 2 GiB RAM and 12 GiB disk. Factory checks
											available resources before starting the VM.
										</p>
									</>
								)}
							</div>
						</details>
						<details className="expand-group">
							<summary>
								<ChevronDown size={18} />
								Network<span>{network(value)}</span>
							</summary>
							<div className="accordion-body scratch-network">
								<NetworkFields value={value} set={set} />
								<label className="field">
									<span>When the agent changes VM connections</span>
									<select
										value={value.auto_network ? "allow" : "ask"}
										onChange={({ target }) =>
											set({ auto_network: target.value === "allow" })
										}
									>
										<option value="ask">Ask first</option>
										<option value="allow">Allow within these limits</option>
									</select>
								</label>
							</div>
						</details>
						{onManage && (
							<>
								<button type="button" disabled={dirty} onClick={onManage}>
									{provisioned
										? "VM status and actions…"
										: "Create or manage VM…"}
								</button>
								{dirty && (
									<p className="field-help">
										Save these changes before managing the VM.
									</p>
								)}
							</>
						)}
					</>
				)}
			</div>
		</details>
	);
}
