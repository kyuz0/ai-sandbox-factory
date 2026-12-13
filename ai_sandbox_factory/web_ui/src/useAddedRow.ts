import { useLayoutEffect, useRef } from "react";

// Focus only rows added by this button, never a restored draft.
export function useAddedRow(count: number) {
	const list = useRef<HTMLDivElement>(null);
	const pending = useRef(false);
	useLayoutEffect(() => {
		if (!pending.current) return;
		pending.current = false;
		const row = list.current?.querySelectorAll(":scope > fieldset")[count - 1];
		row
			?.querySelector<HTMLElement>(
				"input:enabled,select:enabled,textarea:enabled",
			)
			?.focus();
	}, [count]);
	return {
		list,
		adding: () => {
			pending.current = true;
		},
	};
}
