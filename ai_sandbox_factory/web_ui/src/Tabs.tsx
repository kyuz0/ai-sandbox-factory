import { type ReactNode, useEffect, useId, useRef, useState } from "react";

/** Related views share one surface; focus movement does not trigger async work. */
export function Tabs({
	label,
	items,
	selected,
	onSelect,
	children,
}: {
	label: string;
	items: { id: string; label: string }[];
	selected: string;
	onSelect: (id: string) => void;
	children: ReactNode;
}) {
	const prefix = useId();
	const [focused, setFocused] = useState(selected);
	const controls = useRef(new Map<string, HTMLButtonElement>());
	useEffect(() => setFocused(selected), [selected]);
	return (
		<div className="tabbed-surface">
			<div
				className="content-tabs"
				role="tablist"
				aria-label={label}
				onBlur={(event) => {
					if (!event.currentTarget.contains(event.relatedTarget))
						setFocused(selected);
				}}
			>
				{items.map((item, index) => (
					<button
						key={item.id}
						type="button"
						role="tab"
						ref={(element) => {
							if (element) controls.current.set(item.id, element);
							else controls.current.delete(item.id);
						}}
						id={`${prefix}-tab-${index}`}
						aria-controls={`${prefix}-panel-${index}`}
						aria-selected={selected === item.id}
						tabIndex={focused === item.id ? 0 : -1}
						onFocus={() => setFocused(item.id)}
						onClick={() => {
							if (selected !== item.id) onSelect(item.id);
						}}
						onKeyDown={(event) => {
							const next =
								event.key === "ArrowRight"
									? (index + 1) % items.length
									: event.key === "ArrowLeft"
										? (index + items.length - 1) % items.length
										: event.key === "Home"
											? 0
											: event.key === "End"
												? items.length - 1
												: null;
							if (next === null) return;
							event.preventDefault();
							const target = controls.current.get(items[next].id);
							target?.focus({ preventScroll: true });
							target?.scrollIntoView({ block: "nearest", inline: "nearest" });
						}}
					>
						{item.label}
					</button>
				))}
			</div>
			{items.map((item, index) => (
				<section
					key={item.id}
					className="content-tab-panel"
					id={`${prefix}-panel-${index}`}
					role="tabpanel"
					aria-labelledby={`${prefix}-tab-${index}`}
					hidden={selected !== item.id}
					tabIndex={selected === item.id ? 0 : -1}
				>
					{selected === item.id ? children : null}
				</section>
			))}
		</div>
	);
}
