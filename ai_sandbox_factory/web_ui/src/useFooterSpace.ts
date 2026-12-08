import { useCallback } from "react";

const activeFooters = new Set<HTMLElement>();

function reserveViewport() {
	const blocked = Array.from(activeFooters)
		.filter(
			(element) =>
				element.isConnected &&
				getComputedStyle(element).visibility !== "hidden",
		)
		.map((element) => element.getBoundingClientRect())
		.filter(
			(rectangle) =>
				rectangle.width > 0 &&
				rectangle.height > 0 &&
				rectangle.top < window.innerHeight &&
				rectangle.bottom > 0,
		)
		.map((rectangle) => window.innerHeight - rectangle.top + 20);
	document.documentElement.style.setProperty(
		"--draft-scroll-reserve",
		`${Math.max(0, ...blocked)}px`,
	);
}

/** Reserve the measured action footer height, including wrapped narrow layouts. */
export function useFooterSpace(enabled = true) {
	return useCallback(
		(element: HTMLElement | null) => {
			if (!element || !enabled) return;
			const page = element.closest<HTMLElement>(".settings-page");
			activeFooters.add(element);
			const sync = () => {
				if (!activeFooters.has(element) || !element.isConnected) return;
				element
					?.closest<HTMLElement>(".settings-page")
					?.style.setProperty(
						"--draft-footer-height",
						`${element.getBoundingClientRect().height}px`,
					);
				reserveViewport();
			};
			const observer = new ResizeObserver(sync);
			observer.observe(element);
			window.addEventListener("resize", sync);
			sync();
			return () => {
				activeFooters.delete(element);
				observer.disconnect();
				window.removeEventListener("resize", sync);
				page?.style.removeProperty("--draft-footer-height");
				reserveViewport();
			};
		},
		[enabled],
	);
}
