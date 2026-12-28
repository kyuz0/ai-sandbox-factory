import { Ellipsis } from "lucide-react";
import {
	useCallback,
	useEffect,
	useId,
	useLayoutEffect,
	useRef,
	useState,
} from "react";
import { createPortal } from "react-dom";

interface Action {
	label: string;
	onSelect: () => void;
	danger?: boolean;
}

/** Secondary actions live above the table, without changing its row layout. */
export function ActionMenu({
	name,
	actions,
	disabled = false,
}: {
	name: string;
	actions: Action[];
	disabled?: boolean;
}) {
	const id = useId();
	const trigger = useRef<HTMLButtonElement>(null);
	const panel = useRef<HTMLDivElement>(null);
	const edge = useRef<"first" | "last">("first");
	const focused = useRef(false);
	const [open, setOpen] = useState(false);
	const [position, setPosition] = useState<{
		left: number;
		top: number;
	} | null>(null);
	const close = useCallback((restoreFocus = false) => {
		setOpen(false);
		setPosition(null);
		if (restoreFocus) trigger.current?.focus({ preventScroll: true });
	}, []);
	useEffect(() => {
		if (disabled) close();
	}, [disabled, close]);
	const place = useCallback(() => {
		const anchor = trigger.current?.getBoundingClientRect();
		const menu = panel.current?.getBoundingClientRect();
		if (!anchor || !menu) return;
		if (
			anchor.bottom <= 0 ||
			anchor.top >= innerHeight ||
			anchor.right <= 0 ||
			anchor.left >= innerWidth
		) {
			close();
			return;
		}
		const left = Math.max(
			12,
			Math.min(anchor.right - menu.width, innerWidth - menu.width - 12),
		);
		const top = Math.max(
			12,
			Math.min(
				anchor.bottom + menu.height + 8 <= innerHeight - 12
					? anchor.bottom + 8
					: anchor.top - menu.height - 8,
				innerHeight - menu.height - 12,
			),
		);
		setPosition((current) =>
			current?.left === left && current.top === top ? current : { left, top },
		);
	}, [close]);
	useLayoutEffect(() => {
		if (!open) return;
		focused.current = false;
		place();
	}, [open, place]);
	useLayoutEffect(() => {
		if (!open || !position || focused.current) return;
		focused.current = true;
		const items =
			panel.current?.querySelectorAll<HTMLButtonElement>("[role=menuitem]");
		const item =
			edge.current === "last" ? items?.[items.length - 1] : items?.[0];
		// In short windows the menu itself scrolls. Keep keyboard focus visible.
		item?.focus();
	}, [open, position]);
	useEffect(() => {
		if (!open) return;
		const outside = (event: Event) => {
			if (
				event.target instanceof Node &&
				!panel.current?.contains(event.target) &&
				!trigger.current?.contains(event.target)
			)
				close();
		};
		const dismissOnEscape = (event: KeyboardEvent) => {
			if (event.key === "Escape") {
				event.preventDefault();
				close(true);
			}
		};
		document.addEventListener("pointerdown", outside);
		document.addEventListener("focusin", outside);
		document.addEventListener("keydown", dismissOnEscape);
		window.addEventListener("resize", place);
		window.addEventListener("scroll", place, true);
		return () => {
			document.removeEventListener("pointerdown", outside);
			document.removeEventListener("focusin", outside);
			document.removeEventListener("keydown", dismissOnEscape);
			window.removeEventListener("resize", place);
			window.removeEventListener("scroll", place, true);
		};
	}, [open, close, place]);
	return (
		<>
			<button
				ref={trigger}
				type="button"
				disabled={disabled}
				className="icon-button action-menu-trigger"
				aria-label={`More actions for ${name}`}
				aria-haspopup="menu"
				aria-expanded={open}
				aria-controls={open ? id : undefined}
				onClick={() => {
					edge.current = "first";
					if (open) close();
					else setOpen(true);
				}}
				onKeyDown={(event) => {
					if (event.key === "ArrowDown" || event.key === "ArrowUp") {
						event.preventDefault();
						edge.current = event.key === "ArrowUp" ? "last" : "first";
						setOpen(true);
					}
				}}
			>
				<Ellipsis size={20} />
			</button>
			{open
				? createPortal(
						<div
							ref={panel}
							id={id}
							role="menu"
							aria-label={`Actions for ${name}`}
							className="action-menu"
							style={{
								left: position?.left ?? 0,
								top: position?.top ?? 0,
								visibility: position ? "visible" : "hidden",
							}}
							onKeyDown={(event) => {
								const items = Array.from(
									panel.current?.querySelectorAll<HTMLButtonElement>(
										"[role=menuitem]",
									) ?? [],
								);
								const current = items.indexOf(
									document.activeElement as HTMLButtonElement,
								);
								let next: number | undefined;
								if (event.key === "ArrowDown")
									next = (current + 1) % items.length;
								if (event.key === "ArrowUp")
									next = (current + items.length - 1) % items.length;
								if (event.key === "Home") next = 0;
								if (event.key === "End") next = items.length - 1;
								if (next !== undefined) {
									event.preventDefault();
									items[next]?.focus();
								}
								if (event.key === "Tab") close(true);
							}}
						>
							{actions.map((action) => (
								<button
									key={action.label}
									type="button"
									role="menuitem"
									tabIndex={-1}
									disabled={disabled}
									className={action.danger ? "destructive-action" : undefined}
									onClick={() => {
										close(true);
										action.onSelect();
									}}
								>
									{action.label}
								</button>
							))}
						</div>,
						document.body,
					)
				: null}
		</>
	);
}
