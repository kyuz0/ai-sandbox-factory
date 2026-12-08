import { useEffect, useRef } from "react";

/** Reserve the measured action footer height, including wrapped narrow layouts. */
export function useFooterSpace(enabled = true) {
	const footer = useRef<HTMLElement>(null);
	useEffect(() => {
		if (!enabled) return;
		const element = footer.current;
		const observer = new ResizeObserver(() => {
			element
				?.closest<HTMLElement>(".settings-page")
				?.style.setProperty(
					"--draft-footer-height",
					`${element.getBoundingClientRect().height}px`,
				);
		});
		if (element) observer.observe(element);
		return () => observer.disconnect();
	}, [enabled]);
	return footer;
}
